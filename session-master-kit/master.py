#!/usr/bin/env python3
"""Provider-neutral master session lock for supported AI coding assistants in one project (see INSTRUCTIONS.md of the session-master kit).

Session identity uses available provider host/session metadata; never substitute a short-lived CLI or helper PID.
Install (10.0.0): this folder is <project>/session-master-kit/ (master.py, tools, templates/, plugins/, session-master.json);
`master.py install PROJECT` copies it there, `master.py migrate` moves an older tools/session-master/ (or a fork) into it.
Project: the folder above <project>/session-master-kit/; other locations: $SESSION_MASTER_PROJECT_DIR and provider-specific compatibility aliases, else the nearest folder with .git/.claude.
State dir: $SESSION_MASTER_DIR (provider-specific compatibility aliases are also accepted), else config "state_dir", else ~/.cache/claude-master/<project folder name>/ (legacy default; lock, inbox, procs registry).
Project config (optional): session-master-kit/session-master.json (older location .claude/session-master.json is read too; the
kit-folder file wins per key), see INSTRUCTIONS.md.

  python3 -I session-master-kit/master.py claim NAME   # this session becomes master (run at session start)
  python3 -I session-master-kit/master.py status       # who is master, alive?, older sessions
  python3 -I session-master-kit/master.py who [--me NAME]  # live master name; no live master -> youngest repo session elected (--me: claim if it is me)
  python3 -I session-master-kit/master.py am-i         # exit 0 = this session is master (or no live master)
  python3 -I session-master-kit/master.py hook         # PreToolUse hook (.claude/settings.json): blocks master-only actions
  python3 -I session-master-kit/master.py post --from NAME "TEXT"   # durable copy of a report/question for the master; prints master name
  python3 -I session-master-kit/master.py inbox        # master: unread posts (numbered); survives master crashes/changes
  python3 -I session-master-kit/master.py ack N        # master: posts up to N are handled (cursor in the state dir)
  python3 -I session-master-kit/master.py proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]
                                                 # register a long-running process (registry procs.json in the state dir)
  python3 -I session-master-kit/master.py agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]]   # register a sub-agent
                                                 # (10.2.0: --task links it to tasks T<n>; its tokens go to them at agent-done)
  python3 -I session-master-kit/master.py agent-done AGENT [--tokens N --model M --kind K] [--task N[,N]] [--seconds S | --duration-ms MS]
                                                 [--files F --plus P --minus M --assets A]   # finished (+ token ledger line;
                                                 # 10.2.0: + "tokens" events (tokens, time, model id) of the linked tasks, split evenly)
  python3 -I session-master-kit/master.py tokens [--days D]   # token ledger: per kind/model totals, biggest agents (10.2.0: + per task)
  python3 -I session-master-kit/master.py procs [--all] # registered processes + agents: owner, state, what, log tail
  python3 -I session-master-kit/master.py proc-wait [PID ...]  # blocks until one (default: any registered live) process ends; run with
                                                 # Bash run_in_background AND timeout 7200000 (max; the default background limit is 30 min)
                                                 # -> the harness wakes the session when it ends; after a stop by a signal: start it again (9.9.0)

python3 -I session-master-kit/master.py after-demo [--pid N] [--from NAME] "COMMAND"   # queue: runs when the open demo/process (TOOLING busy rules) is gone, or PID N ends
                                               # (9.3.0: the watcher runs DETACHED, own log; a COMMAND starting with "-" is refused)
python3 -I session-master-kit/master.py after-demo-list | after-demo-clear | demo-open [--any]
python3 -I session-master-kit/master.py q-add --title T [--board B] [--where "x,y"] [--asked D] [--default a|TEXT] [--supersedes N] "QUESTION"   # docs/open-questions.md; 9.9.0: label EVERY option "(a) ... (b) ..."; --supersedes N closes Q N as superseded
python3 -I session-master-kit/master.py q-list [--all] [--full] | q-asked N | q-answer N "ANSWER" [--date D]
python3 -I session-master-kit/master.py q-show N | t-show N | q-history N | t-history N | q-reopen N | t-reopen N | ledger-stats | ledger-import   # 9.9.0: append-only ledger (docs/ledger.jsonl) is the source of truth; the .md files are views
python3 -I session-master-kit/master.py t-add --title T [--source S] "TASK"   # tasks file (numbered T<n>, master-only)
python3 -I session-master-kit/master.py t-list [--all] [--full] | t-status N "doing: ..." | t-done N "RESULT" [--date D]
python3 -I session-master-kit/master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]   # 10.2.0: tokens + time
                                               # spent on a task (manual entry; split evenly over several tasks); t-list/t-history/ledger-stats/tokens show them
python3 -I session-master-kit/master.py t-set N --category C | t-redo N --reason R [--note T] | t-spend N --usd X [--provider P] [--requests R] [--redos K]
python3 -I session-master-kit/master.py t-wait N start|end [--reason question|demo|review|other] | t-link N [--q N[,N]] [--demo ID] [--review PATH]
python3 -I session-master-kit/master.py t-size N [--files F] [--plus P] [--minus M] [--assets A] | t-check N [--run R] [--passed P] [--failed F] [--recheck yes|no]
python3 -I session-master-kit/master.py q-cost N [--tokens T] [--usd X] | q-rule N --doc PATH   # 10.2.0: ledger fields (views: "- Ledger:" line when present)
                                               # also: t-add --category C --batch ID; t-done --outcome O [--superseded-by N] [--duplicate-of N];
                                               # t-reopen N --reason R; q-add --task N --agent JOB --session NAME --model ID --source S --category C --blocks N
                                               # --batch ID; q-asked N --reason TEXT; q-answer N TEXT --type default-ok|option|free-text|superseded
python3 -I session-master-kit/master.py report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|kit|activity|tool|file|questions] [--metric tokens|time|usd] [--top N] [--md]
                                               # 10.2.0: what consumes tokens / time / spend; trend vs the previous D days; --md writes a file
python3 -I session-master-kit/master.py brief JOB [--provider P] [--model M] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2[,JOB3]] [--task N[,N]]   # writes the filled agent-brief skeleton to tooling.briefs_dir/JOB.md
python3 -I session-master-kit/master.py brief-check JOB   # exit 1 while the brief file still has <placeholders>
                                               # from the brief template; 9.3.0: also registers the agent (agent-add) + load WARNING
python3 -I session-master-kit/master.py keep-list [--names]   # 9.6.0: jobs no cleanup may delete (named in an OPEN question; status says NOT installed / ready to install / waiting)
python3 -I session-master-kit/master.py close-status --all "REASON" [--min-hours 24] [--dry]   # 9.7.0: close every --list row quiet that long
python3 -I session-master-kit/master.py close-status JOB "REASON" | close-status --list   # 9.6.0: append a dated line + STATUS: DONE (claim/status-all print it for finished jobs without a STATUS line)
python3 -I session-master-kit/master.py q-note N[,N]   # 9.6.0: demo turn-log text: options + what a bare OK means (q-add --default a|TEXT)
python3 -I session-master-kit/master.py code-agents [FILE ...]   # 9.6.0: RUNNING agents whose status/brief names FILE (build-stale.py prints WAIT for them)
python3 -I session-master-kit/master.py status-all   # every not-done agent: status-file age + last STATUS/log line (1 line each);
                                               # 9.3.0: + UNREGISTERED status files (24 h, no final STATUS line), QUIET > 1 h
python3 -I session-master-kit/master.py archive AGENT... | archive --orphaned-before YYYY-MM-DD   # hide old/orphaned agents (kept; procs --all shows them)
python3 -I session-master-kit/master.py start-load    # 9.7.0: chars / ~tokens of every file loaded at session start (CLAUDE.md chain, handover, hard rules, skills, memory index) + total
python3 -I session-master-kit/master.py handover-age # minutes since the handover changed + files changed after it (HANDOVER STALE)
python3 -I session-master-kit/master.py agent-hook   # PostToolUse hook on the Agent tool: auto agent-add (fails open)
python3 -I session-master-kit/master.py stop-hook    # Stop hook: question to the user without a Q<n> -> reminder (fails open)
python3 -I session-master-kit/master.py prompt-hook  # 10.1.0: UserPromptSubmit hook: plugin on_prompt texts -> additionalContext (fails open)
python3 -I session-master-kit/master.py post-hook    # 10.1.0: PostToolUse hook: plugin on_post_tool + large-output nudge + optional auto-reindex (fails open)
python3 -I session-master-kit/master.py version     # kit version (VERSION file; 9.3.0)
python3 -I session-master-kit/master.py help [CMD]  # focused usage for one subcommand (avoids reading master.py)
python3 -I session-master-kit/master.py plugin-api  # concise Plugin API cheat sheet (events, api.* methods, hooks)
python3 -I session-master-kit/master.py stats [show|record|backfill|summary [--days N]|brief|agent-tokens AGENT]   # 9.1.0: token statistics of sessions + agents (session-stats.py); no args = record + 3-line summary; `claim` and `agent-done` run it automatically
python3 -I session-master-kit/master.py platform-check   # v9: self-test of the OS helpers (locks, process table, keep-awake); exit 0 = OK
python3 -I session-master-kit/master.py plugins [--check]   # 9.10.0: loaded/failed/disabled plugins (session-master-kit/plugins/*.py); --check: exit 1 on any problem
python3 -I <kit checkout>/session-master-kit/master.py install PROJECT [--dry-run]   # 10.0.0: install/upgrade into PROJECT/session-master-kit/ (keeps plugins/, briefs/, session-master.json)
python3 -I session-master-kit/master.py migrate [--from DIR] [--update-settings] [--dry-run]   # 10.0.0: move an older install (tools/session-master/ or
                                               # a forked folder) here: plugins, briefs, config; thin forwarders at the old paths
Works on macOS, Linux and Windows (Python 3.8+, stdlib only); all OS differences are in the PLATFORM HELPERS section below.
Agents finish by writing `STATUS: DONE` (or `STATUS: FAILED <why>`) as the LAST line of their status file: procs/proc-wait/status-all
then mark them done ("DONE (status file)") like agent-done.

Master-only (v8): the protected files (default handover, questions file, tasks file) and master.py's q-/t- writes.
Master-only (blocked for other sessions while the master's process lives):
  - Edit/Write of docs/handover.md; Bash commands that write it (>, sed -i, open(...,'w'), write)
  - Bash commands matching "master_only_commands" of the project config (unless they contain "private_marker")
Fails open: no lock, dead master, unreadable lock or any hook error -> allowed.
"""
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

# ======================================================================================================================
# PLATFORM HELPERS (v9): every difference between macOS, Linux and Windows lives in this section. Python 3 stdlib only.
#   locks:     lock_ex / lock_try / lock_un          (fcntl.flock | msvcrt.locking)
#   processes: proc_rows / proc_row / ps / alive / proc_start_time / proc_cwd / is_detached / terminate
#              (macOS: `ps`; Linux: /proc; Windows: ONE PowerShell Get-CimInstance Win32_Process call, cached ~1 s)
#   spawn:     detach_kwargs / run_shell / keepawake_argv
# ======================================================================================================================
PLATFORM = sys.platform  # tests monkeypatch this ("win32", "linux", "darwin")


def is_windows():
	return PLATFORM.startswith("win")


for _s in (sys.stdin, sys.stdout, sys.stderr):  # hook JSON and output are UTF-8 on every OS (Windows default is cp1252)
	try:
		_s.reconfigure(encoding="utf-8", errors="replace")
	except Exception:
		pass

if is_windows():  # text files are UTF-8 on every OS: shadow the builtin open() in this module only
	import builtins as _builtins

	def open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None, **k):
		return _builtins.open(file, mode, buffering, None if "b" in mode else (encoding or "utf-8"), errors, newline, **k)


def lock_ex(f):
	"""Exclusive lock on the open file F (blocks). Windows: one byte at offset 0 via msvcrt.locking, polled."""
	if is_windows():
		import msvcrt
		n = 0
		while True:
			try:
				f.seek(0)
				msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
				return
			except OSError:
				time.sleep(_backoff(n, 0.02, 0.25))	# 10.8.0: bounded jittered backoff instead of a fixed 50 ms poll
				n += 1
	else:
		import fcntl
		fcntl.flock(f, fcntl.LOCK_EX)


def lock_try(f):
	"""Non-blocking exclusive lock: True = got it, False = somebody else holds it."""
	if is_windows():
		import msvcrt
		try:
			f.seek(0)
			msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
			return True
		except OSError:
			return False
	import fcntl
	try:
		fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
		return True
	except OSError:
		return False


def lock_un(f):
	if is_windows():
		import msvcrt
		try:
			f.seek(0)
			msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
		except OSError:
			pass
	else:
		import fcntl
		fcntl.flock(f, fcntl.LOCK_UN)


def _backoff(attempt, base=0.02, cap=0.5):
	"""10.8.0: bounded exponential backoff with jitter (50-100 % of the step) so parallel agents do not retry in lockstep."""
	import random
	return min(cap, base * (2 ** min(int(attempt), 16))) * (0.5 + random.random() / 2)


# ---- 10.8.0 lease locks (T63): a lease is a file {pid, lstart, token, heartbeat, ttl}. The holder refreshes `heartbeat` every ttl/3.
# A lease is reclaimed only when ALL hold: heartbeat older than ttl, owner_state() == "dead" (positive evidence), and the same
# facts hold again under the reclaim guard. A live holder (even a hung one) and an unknown owner are never reclaimed.
LEASE_TTL = 30.0


def _lease_read(path):
	try:
		with open(path, encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else None
	except (OSError, ValueError):
		return None


class _LeaseGuard:
	"""Short flock on PATH.guard: serializes reclaim, heartbeat and release of one lease (flock dies with the process)."""
	def __init__(self, path):
		self.path = path + ".guard"

	def __enter__(self):
		self.f = _builtins_open(self.path, "a+")
		lock_ex(self.f)
		return self

	def __exit__(self, *a):
		try:
			lock_un(self.f)
		finally:
			self.f.close()


def _builtins_open(*a, **k):
	import builtins
	return builtins.open(*a, **k)


def lease_state(path, ttl=None, now=None):
	"""-> 'free' | 'held' (fresh heartbeat) | 'alive' (stale heartbeat, live owner: kept) | 'unknown' (kept) | 'stale' (reclaimable)."""
	d = _lease_read(path)
	now = time.time() if now is None else now
	if d is None:
		if not os.path.exists(path):
			return "free"
		try:
			age = now - os.path.getmtime(path)
		except OSError:
			return "free"
		return "stale" if age > 10 * (ttl or LEASE_TTL) else "unknown"	# unreadable: a crash between create and write
	t = float(d.get("ttl") or ttl or LEASE_TTL)
	if now - float(d.get("heartbeat") or 0) <= t:
		return "held"
	st = owner_state({"pid": d.get("pid"), "lstart": d.get("lstart")})
	return {"dead": "stale", "alive": "alive"}.get(st, "unknown")


def lease_acquire(path, ttl=None, holder="", timeout=None):
	"""Take the lease at PATH (creates it with O_EXCL); wait with bounded jittered backoff, reclaiming a dead holder's lease after its TTL.
	-> token dict (pass to lease_heartbeat / lease_release). TimeoutError when TIMEOUT seconds pass."""
	ttl = float(ttl or LEASE_TTL)
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	me = os.getpid()
	deadline = None if timeout is None else time.time() + timeout
	n = 0
	while True:
		tok = {"pid": me, "lstart": proc_start_time(me), "token": "%d-%d-%d" % (me, int(time.time() * 1000), n),
		       "heartbeat": time.time(), "ttl": ttl, "holder": holder}
		try:
			fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
		except FileExistsError:
			fd = None
		if fd is not None:
			with os.fdopen(fd, "w", encoding="utf-8") as f:
				json.dump(tok, f)
			return tok
		if lease_state(path, ttl) == "stale":
			with _LeaseGuard(path):
				if lease_state(path, ttl) == "stale":	# recheck under the guard: the holder may have heartbeated or been replaced
					try:
						os.unlink(path)
					except FileNotFoundError:
						pass
					continue
		if deadline is not None and time.time() >= deadline:
			raise TimeoutError("lease %s held by %s" % (path, (_lease_read(path) or {}).get("holder") or "unknown"))
		time.sleep(_backoff(n))
		n += 1


def lease_heartbeat(path, tok):
	"""Refresh the heartbeat; False when the lease is no longer ours (reclaimed or replaced)."""
	with _LeaseGuard(path):
		d = _lease_read(path)
		if not d or d.get("token") != tok["token"]:
			return False
		d["heartbeat"] = tok["heartbeat"] = time.time()
		tmp = "%s.tmp.%d" % (path, os.getpid())
		with _builtins_open(tmp, "w", encoding="utf-8") as f:
			json.dump(d, f)
		os.replace(tmp, path)
		return True


def lease_release(path, tok):
	with _LeaseGuard(path):
		d = _lease_read(path)
		if d and d.get("token") == tok["token"]:
			try:
				os.unlink(path)
			except FileNotFoundError:
				pass


class lease:
	"""with lease(path, ttl, holder): ... holds the lease; a daemon thread refreshes the heartbeat every ttl/3 while the block runs."""
	def __init__(self, path, ttl=None, holder="", timeout=None):
		self.path, self.ttl, self.holder, self.timeout = path, float(ttl or LEASE_TTL), holder, timeout

	def __enter__(self):
		import threading
		self.tok = lease_acquire(self.path, self.ttl, self.holder, self.timeout)
		self._stop = threading.Event()
		def beat():
			while not self._stop.wait(self.ttl / 3):
				try:
					if not lease_heartbeat(self.path, self.tok):
						return
				except Exception:
					pass
		self._t = threading.Thread(target=beat, daemon=True)
		self._t.start()
		return self.tok

	def __exit__(self, *a):
		self._stop.set()
		self._t.join(2)
		lease_release(self.path, self.tok)


_PS_RE = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\S+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+(.*)$")
_WIN_PS_SCRIPT = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ErrorActionPreference='SilentlyContinue';"
                  "Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{p=[int]$_.ProcessId;pp=[int]$_.ParentProcessId;"
                  "c=$(if($_.CommandLine){$_.CommandLine}else{$_.Name});"
                  "s=$(if($_.CreationDate){([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds()}else{0})} } | ConvertTo-Json -Compress")
_WIN_CACHE = [0.0, []]


def etime_seconds(s):
	days, _, rest = s.strip().rpartition("-")
	parts = [int(x) for x in rest.split(":")]
	while len(parts) < 3:
		parts.insert(0, 0)
	return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def _rows_ps(pid=None):
	"""macOS (and Linux without /proc): rows from `ps`. Row = {pid, ppid, cmd, start (ps lstart text), age (seconds)}."""
	args = ["ps", "-o", "pid=,ppid=,etime=,lstart=,command=", "-p", str(pid)] if pid else ["ps", "-axo", "pid=,ppid=,etime=,lstart=,command="]
	try:
		out = subprocess.run(args, capture_output=True, text=True, timeout=15).stdout
	except Exception:
		return []
	rows = []
	for line in out.splitlines():
		m = _PS_RE.match(line)
		if m:
			try:
				age = etime_seconds(m.group(3))
			except Exception:
				age = 0
			rows.append({"pid": int(m.group(1)), "ppid": int(m.group(2)), "cmd": m.group(5).strip(), "start": m.group(4), "age": age})
	return rows


def _row_proc(pid, hz=None, up=None):
	"""Linux: one row from /proc/PID (None = gone or zombie)."""
	try:
		with open("/proc/%d/stat" % pid, "rb") as f:
			s = f.read().decode("utf-8", "replace")
		with open("/proc/%d/cmdline" % pid, "rb") as f:
			raw = f.read().decode("utf-8", "replace")
	except OSError:
		return None
	rest = s[s.rfind(")") + 2:].split()
	if len(rest) < 20 or rest[0] == "Z":
		return None
	hz = hz or os.sysconf("SC_CLK_TCK")
	if up is None:
		try:
			with open("/proc/uptime") as f:
				up = float(f.read().split()[0])
		except Exception:
			up = 0.0
	cmd = raw.replace("\0", " ").strip() or "[" + s[s.find("(") + 1:s.rfind(")")] + "]"
	return {"pid": pid, "ppid": int(rest[1]), "cmd": cmd, "start": rest[19], "age": max(0, int(up - int(rest[19]) / float(hz)))}


def _rows_win():
	"""Windows: one PowerShell call, cached ~1 s per invocation."""
	if time.time() - _WIN_CACHE[0] < 1.0 and _WIN_CACHE[1]:
		return _WIN_CACHE[1]
	rows = []
	for exe in ("powershell", "pwsh"):
		try:
			out = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", _WIN_PS_SCRIPT], capture_output=True, timeout=60).stdout
			data = json.loads(out.decode("utf-8", "replace").strip() or "[]")
		except Exception:
			continue
		if isinstance(data, dict):
			data = [data]
		now = time.time()
		for d in data:
			rows.append({"pid": int(d["p"]), "ppid": int(d["pp"]), "cmd": str(d.get("c") or ""), "start": str(d.get("s", 0)),
			             "age": max(0, int(now - float(d.get("s") or now)))})
		break
	_WIN_CACHE[0], _WIN_CACHE[1] = time.time(), rows
	return rows


def _has_proc():
	return PLATFORM.startswith("linux") and os.path.isdir("/proc/self")


def proc_rows():
	"""All processes: list of {pid, ppid, cmd, start, age}."""
	if is_windows():
		return _rows_win()
	if _has_proc():
		try:
			with open("/proc/uptime") as f:
				up = float(f.read().split()[0])
		except Exception:
			up = 0.0
		hz = os.sysconf("SC_CLK_TCK")
		rows = (_row_proc(int(n), hz, up) for n in os.listdir("/proc") if n.isdigit())
		return [r for r in rows if r]
	return _rows_ps()


def proc_row(pid):
	try:
		pid = int(pid)
	except Exception:
		return None
	if is_windows():
		return next((r for r in _rows_win() if r["pid"] == pid), None)
	if _has_proc():
		return _row_proc(pid)
	rows = _rows_ps(pid)
	return rows[0] if rows else None


def ps(pid):
	"""(ppid, command) of a live process, else None."""
	r = proc_row(pid)
	return (r["ppid"], r["cmd"]) if r else None


def alive(pid):
	return bool(pid) and proc_row(pid) is not None


def proc_start_time(pid):
	"""Identity token of a process incarnation (PIDs are reused): ps lstart text (macOS), /proc start ticks (Linux), epoch seconds (Windows)."""
	r = proc_row(pid)
	return r["start"] if r else ""


def owner_state(lock):
	"""Missing process visibility is inconclusive. Only elect after positive evidence of death or PID reuse."""
	if not lock:
		return "none"
	pid = lock.get("pid")
	if type(pid) is not int or pid <= 0:
		return "unknown"
	try:
		row = proc_row(pid)
		if row:
			start = lock.get("lstart")
			if start and row.get("start") in ("", "0", None):
				return "unknown"
			return "dead" if start and start != row.get("start") else "alive"
		if is_windows():
			# Never use kill(pid, 0) on Windows. Require a functioning process inventory.
			rows = _rows_win()
			if any(r["pid"] == os.getpid() for r in rows) and not any(r["pid"] == pid for r in rows):
				return "dead"
		else:
			# A successful existence check alone cannot verify the process incarnation.
			os.kill(pid, 0)
	except ProcessLookupError:
		return "dead"
	except (OSError, OverflowError, ValueError):
		pass
	return "unknown"


def is_detached(pid):
	"""Parent is init (POSIX) or gone (Windows)."""
	r = proc_row(pid)
	if not r:
		return False
	if is_windows():
		return not any(x["pid"] == r["ppid"] for x in _rows_win())
	return r["ppid"] == 1


def proc_cwd(pid):
	"""Working directory of a process; None when unknown (Windows has no cheap way)."""
	if is_windows():
		return None
	if _has_proc():
		try:
			return os.readlink("/proc/%d/cwd" % int(pid))
		except OSError:
			return None
	try:
		out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=10).stdout
	except Exception:
		return None
	return next((l[1:] for l in out.splitlines() if l.startswith("n")), None)


def terminate(pid):
	"""SIGTERM (POSIX) / TerminateProcess (Windows, via os.kill)."""
	import signal
	os.kill(int(pid), signal.SIGTERM)


def cmd_tokens(cmd):
	"""Command line -> tokens. Windows: quote-aware (paths with spaces); POSIX: plain split."""
	if is_windows():
		return [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', cmd)]
	return cmd.split()


def exe_name(cmd):
	"""Executable name of a command line (basename; Windows: lower case without .exe)."""
	toks = cmd_tokens(cmd)
	if not toks:
		return ""
	if not is_windows():
		return os.path.basename(toks[0])
	n = re.split(r"[\\/]", toks[0])[-1].lower()
	return n[:-4] if n.endswith(".exe") else n


def is_claude_cmd(cmd):
	"""The claude CLI: executable `claude` (claude.exe on Windows), or node/bun running a claude-code script."""
	n = exe_name(cmd)
	if n == "claude":
		return True
	if n in ("node", "bun"):
		return any(re.search(r"[\\/]claude-code[\\/]|[\\/]claude[\\/.]|[\\/]claude$", t) for t in cmd_tokens(cmd)[1:4])
	return False


def _load_providers():
	import importlib.util
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers.py")
		spec = importlib.util.spec_from_file_location("session_master_providers", path)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


P = _load_providers()


def detect_provider_cmd(cmd):
	"""10.4.0: provider of CMD ('claude' | 'gemini' | 'gpt' | None)."""
	return P.detect_provider_cmd(cmd, win=is_windows())


def is_agent_session_cmd(cmd):
	"""10.4.0: True for any supported AI session process (Claude, Gemini/Antigravity, GPT/Codex)."""
	return detect_provider_cmd(cmd) is not None


def detach_kwargs():
	"""Popen kwargs that detach the child from this process/terminal."""
	if is_windows():
		return {"creationflags": 0x00000008 | 0x00000200 | 0x08000000}  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
	return {"start_new_session": True}


def run_shell(cmd, cwd, out):
	"""Run a queued command line, output into file OUT; returns the exit code. $MASTER_SHELL (path to bash) wins; else bash/sh on POSIX,
	cmd.exe (shell=True) on Windows."""
	kw = dict(cwd=cwd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
	sh = os.environ.get("MASTER_SHELL")
	if sh:
		return subprocess.run([sh, "-c", cmd], **kw).returncode
	if is_windows():
		return subprocess.run(cmd, shell=True, **kw).returncode
	return subprocess.run([shutil.which("bash") or "/bin/sh", "-c", cmd], **kw).returncode


KEEPAWAKE_MARKER = "master-keep-awake"
_WIN_AWAKE = ("import ctypes,time;ctypes.windll.kernel32.SetThreadExecutionState(0x80000000|0x1|0x2);time.sleep(%d)  # " + KEEPAWAKE_MARKER)


def keepawake_argv(seconds):
	"""Command that keeps the machine awake for SECONDS, or None when this OS has no tool (then keep-awake is a no-op)."""
	if is_windows():
		return [sys.executable, "-I", "-c", _WIN_AWAKE % seconds]
	if shutil.which("caffeinate"):
		return ["caffeinate", "-dimsu", "-t", str(seconds)]
	if shutil.which("systemd-inhibit") and shutil.which("sleep"):
		return ["systemd-inhibit", "--what=idle:sleep", "--who=session-master", "--why=agents working", "sleep", str(seconds)]
	return None


def keepawake_alive(pid):
	r = proc_row(pid) if pid else None
	return bool(r) and any(k in r["cmd"] for k in ("caffeinate", "systemd-inhibit", KEEPAWAKE_MARKER))


def load_1min():
	"""1-minute load average; None where the OS has none (Windows). $MASTER_TEST_LOAD overrides (tests)."""
	v = os.environ.get("MASTER_TEST_LOAD")
	if v:
		return float(v)
	try:
		return os.getloadavg()[0]
	except (AttributeError, OSError):
		return None


_SPAWN_DETACHED = ("import subprocess,sys\n"
                   "kw={'creationflags':0x00000008|0x00000200|0x08000000} if sys.platform.startswith('win') else {'start_new_session':True}\n"
                   "log=open(sys.argv[1],'a')\n"
                   "p=subprocess.Popen(sys.argv[2:],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,close_fds=True,**kw)\n"
                   "print(p.pid)\n")


def spawn_detached(argv, log):
	"""9.3.0: start ARGV fully DETACHED from this session: a short-lived middle process starts it in a new session (Windows: detached
	process group) and exits at once, so its parent is init (POSIX) / gone (Windows) and it outlives the session that queued it.
	Output -> LOG (appended). Returns the pid."""
	os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
	r = subprocess.run([sys.executable, "-I", "-c", _SPAWN_DETACHED, log] + list(argv), stdin=subprocess.DEVNULL,
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
	return int(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])

KIT_FOLDER = "session-master-kit"	# 10.0.0: installed folder name, <project>/session-master-kit/
KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def find_project():
	"""10.0.0: master.py in <project>/session-master-kit/ -> <project> (independent of cwd, so imported tools resolve the same project).
	Other locations: $SESSION_MASTER_PROJECT_DIR and provider-specific compatibility aliases, else nearest folder above cwd with project markers."""
	if os.path.basename(KIT_DIR) == KIT_FOLDER:
		return os.path.dirname(KIT_DIR)
	p = P.env_project_dir()
	if p:
		return p
	d = os.getcwd()
	while d != os.path.dirname(d):
		if any(os.path.isdir(os.path.join(d, m)) for m in (".git", ".claude", ".agents", ".gemini", ".codex")):
			return d
		d = os.path.dirname(d)
	return os.getcwd()


def config_paths(project=None, kit_dir=None):
	"""10.0.0: config files in load order: <project>/.claude/session-master.json (older location), then
	<kit folder>/session-master.json; keys of a later file replace the same keys of an earlier one."""
	return [os.path.join(project or PROJECT, ".claude", "session-master.json"), os.path.join(kit_dir or KIT_DIR, "session-master.json")]


def load_config():
	cfg = {}
	for p in config_paths():
		try:
			with open(p, encoding="utf-8") as _f:
				d = json.load(_f)
			if isinstance(d, dict):
				cfg.update(d)
		except Exception:
			pass
	return cfg


PROJECT = find_project()
KIT_REL = os.path.relpath(KIT_DIR, PROJECT).replace(os.sep, "/") if os.path.splitdrive(KIT_DIR)[0] == os.path.splitdrive(PROJECT)[0] else KIT_DIR
CONFIG = load_config()
STATE = P.env_state_dir() or (os.path.normpath(os.path.join(PROJECT, os.path.expanduser(CONFIG["state_dir"])))
                              if CONFIG.get("state_dir") else
                              os.path.expanduser("~/.cache/claude-master/" + os.path.basename(PROJECT)))
LOCK = os.path.join(STATE, "master.json")
GUARD = LOCK + ".flock"
FENCE_FILE = os.path.join(STATE, "master-fence.token")
INBOX = os.path.join(STATE, "master-inbox.jsonl")
CURSOR = INBOX.replace(".jsonl", ".cursor")
# 10.0.0: texts a project may reword (config "messages": {KEY: "text with {fields}"}); a bad template falls back to the default
MESSAGES = {
	"blocked_protected": "protected files are written only by the master session",	# {file}
	"blocked_master_only": "this command is master-only",	# {marker}; " (allowed with ...)" is added when private_marker is set
	"blocked_rules": "see the project's AGENTS.md/CLAUDE.md 'Master session' rules.",
	"stop_hook": "q-add before asking (the last message asks the user a question without a Q<n> number: master.py q-add --title T "
	             "\"question\", then name it by number)",
	"inbox_act": "-> act on them (handover 'Running'/'Open user items'), then: master.py ack {n}",
	"older_session_close": "{kit}/session-procs.py {pid}",	# {kit} = this folder relative to the project, {pid}
	"elected": "'no master lock: you are elected (youngest), run {kit}/master.py claim <your name>'",
	"brief_fill": "now fill sections 1 (user's words), 2 goal, 3 acceptance checks, 4 out of scope",
}


def msg(key, **fields):
	"""MESSAGES[key] (or config "messages"[key]) formatted with FIELDS (+ kit = KIT_REL)."""
	fields.setdefault("kit", KIT_REL)
	custom = (CONFIG.get("messages") or {}).get(key) if isinstance(CONFIG.get("messages"), dict) else None
	for t in ([custom] if isinstance(custom, str) else []) + [MESSAGES[key]]:
		try:
			return t.format(**fields)
		except Exception:
			continue
	return MESSAGES[key]


PROTECTED_FILES = tuple(CONFIG.get("protected_files", ["docs/handover.md", "docs/open-questions.md", "docs/open-tasks.md", "docs/ledger.jsonl"]))
# Existing project configurations predate the optional improvement ledger.
if "docs/master-improvement-ledger.jsonl" not in PROTECTED_FILES:
	PROTECTED_FILES += ("docs/master-improvement-ledger.jsonl",)
_cmds = CONFIG.get("master_only_commands", [])
MAIN_CACHE_TOOLS = re.compile("|".join("(?:%s)" % c for c in _cmds)) if _cmds else None
PRIVATE_MARKER = CONFIG.get("private_marker", "")
WRITE_HINT = re.compile(r">|sed\s+-i|open\([^)]*['\"][wa]|\.write|tee\s|cp\s|mv\s|python3?\s+-\s*<<")


def session_pid_and_provider(start=None):
	"""10.4.0: nearest ancestor matching Claude, Gemini/Antigravity, or GPT/Codex -> (pid, provider).
	Fallback: $SESSION_MASTER_PID / $CLAUDE_SESSION_PID / $GEMINI_SESSION_PID / $CODEX_SESSION_PID."""
	pid = start or os.getppid()
	for _ in range(30):
		info = ps(pid)
		if not info:
			break
		ppid, cmd = info
		prov = detect_provider_cmd(cmd)
		if prov:
			return pid, prov
		if pid <= 1:
			break
		pid = ppid
	env_pid = P.env_session_pid()
	if env_pid and env_pid != os.getpid() and alive(env_pid):
		info = ps(env_pid)
		prov = detect_provider_cmd(info[1]) if info else None
		return env_pid, prov or P.env_provider_hint()
	return None, P.env_provider_hint()


def session_pid(start=None):
	"""Nearest ancestor whose command is a supported agent session (claude, agy/gemini, codex), or session PID env var."""
	return session_pid_and_provider(start)[0]


def session_provider(start=None):
	"""10.4.0: detected provider of the current session ('claude' | 'gemini' | 'gpt' | None). An explicit $SESSION_MASTER_PROVIDER wins."""
	explicit = (os.environ.get("SESSION_MASTER_PROVIDER") or "").strip().lower()
	if explicit in P.PROVIDERS:
		return explicit
	return session_pid_and_provider(start)[1]


def read_lock():
	try:
		with open(LOCK) as f:
			lock = json.load(f)
		if isinstance(lock, dict) and lock:
			return lock
	except FileNotFoundError:
		return None
	except (OSError, ValueError):
		pass
	return {"name": "unreadable master lock", "pid": None}


def write_lock(data):
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	tmp = LOCK + ".tmp"
	with open(tmp, "w") as f:
		json.dump(data, f, indent=1)
	os.replace(tmp, LOCK)


def current_fence_token():
	"""Return the current monotonic master fencing token (int >= 0)."""
	lock = read_lock()
	if isinstance(lock, dict) and lock.get("fence_token") is not None:
		try:
			return int(lock["fence_token"])
		except (TypeError, ValueError):
			pass
	try:
		with open(FENCE_FILE) as f:
			return int(f.read().strip() or 0)
	except Exception:
		return 0


def _next_fence_token(old_lock=None):
	"""Allocate and persist the next strictly monotonic fencing token (caller holds GUARD lock)."""
	cur = 0
	try:
		with open(FENCE_FILE) as f:
			cur = int(f.read().strip() or 0)
	except Exception:
		cur = 0
	if isinstance(old_lock, dict) and old_lock.get("fence_token") is not None:
		try:
			cur = max(cur, int(old_lock["fence_token"]))
		except (TypeError, ValueError):
			pass
	nxt = cur + 1
	os.makedirs(os.path.dirname(FENCE_FILE), exist_ok=True)
	tmp = FENCE_FILE + ".tmp." + str(os.getpid())
	with open(tmp, "w") as f:
		f.write(str(nxt))
	os.replace(tmp, FENCE_FILE)
	return nxt


def session_ids(pid):
	"""9.4.0 / 10.4.0: this session's provider, session id, and optional messaging socket."""
	ids = P.env_session_ids(pid, provider=session_provider())
	# Codex forks can share a root ID and agent process. A thread ID can exclude a sibling, never grant ownership.
	if ids.get("provider") == "gpt" and os.environ.get("CODEX_THREAD_ID"):
		ids["thread_id"] = os.environ["CODEX_THREAD_ID"]
	return ids


def claim(name):
	me, prov = session_pid_and_provider()
	if not me or me == os.getpid():
		sys.exit("cannot find this session's agent process. Retry with host process access or a verified SESSION_MASTER_PID. Session IDs alone do not prove ownership.")
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		old = read_lock() or {}
		if owner_state(old) == "unknown":
			sys.exit("master ownership UNKNOWN: cannot verify the prior process. Retry with host process access. Lock unchanged.")
		start = proc_start_time(me)
		if not start or start == "0":
			sys.exit("cannot verify this session's process start time. Lock unchanged.")
		expected = os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if expected and expected != str(current_fence_token()):
			sys.exit("stale fence: master changed before claim. Lock unchanged.")
		prev = [p for p in old.get("previous", []) if alive(p.get("pid"))]
		if old.get("pid") and old.get("pid") != me and owner_state(old) == "alive":
			prev.insert(0, {k: old.get(k) for k in ("name", "pid", "since", "session_id", "socket", "lstart")})
		prev = [p for p in prev if p.get("pid") != me]
		fence = _next_fence_token(old)
		write_lock({"name": name, "pid": me, "lstart": start, "fence_token": fence, "since": time.strftime("%Y-%m-%d %H:%M:%S"), "previous": prev, **session_ids(me)})
	print(f"MASTER = {name} (pid {me}, fence #{fence}" + (f", provider {prov}" if prov else "") + ")")
	plugin_event("master_claim", name=name, pid=me, fence_token=fence, previous_master=old.get("name") if old.get("pid") != me else None,
	             older_sessions=[p.get("name") for p in prev], lock_path=LOCK, inbox_path=INBOX)	# 10.1.0
	for p in prev:
		# 9.4.0 (2026-12-08): a resumed/restarted session keeps its pid but ListAgents may show it under ANOTHER name than the one
		# it claimed with; match it by pid/socket (cross-session messages show from="uds:<socket>"), archive it by session id.
		ids = (f"; messaging socket {p['socket']} (= the from=\"uds:...\" of its messages; its ListAgents name may differ from "
		       f"'{p['name']}')" if p.get("socket") else f"; its ListAgents name may differ from '{p['name']}': match it by pid")
		arch = f"; archive target session id {p['session_id']}" if p.get("session_id") else ""
		print(f"older session still alive: {p['name']} pid {p['pid']}{ids}{arch} -> tell it you are master; close it via "
		      + msg("older_session_close", pid=p["pid"]))
	posts, cur = read_inbox()
	if len(posts) > cur and not os.environ.get("MASTER_NO_INBOX_HINT"):	# T80: handover-start prints the inbox block itself
		print(f"INBOX: {len(posts) - cur} unread post(s) from older sessions -> master.py inbox")
	live = adopt(name)
	if live:
		print(f"ADOPTED {len(live)} running process(es)/agent(s) -> `master.py procs`; watch: Bash run_in_background `master.py proc-wait`")
	unreg_lines(claim_view=True)
	handover_stale_line()
	start_load_line()
	lessons_claim_lines()	# 9.6.0: close-status hints, context-cap check, build hint
	plugin_print("claim")	# 9.10.0: plugin claim lines (load problems: stderr, printed by main)
	if os.environ.get("MASTER_NO_STATS") != "1":
		run_stats(["brief"])	# 9.1.0: record the token statistics of the newest session + its agents (best effort)


PROCS = os.path.join(STATE, "procs.json")


def read_procs():
	try:
		with open(PROCS) as f:
			return json.load(f)
	except Exception:
		return []


def write_procs(procs):
	tmp = PROCS + ".tmp"
	with open(tmp, "w") as f:
		json.dump(procs, f, indent=1)
	os.replace(tmp, PROCS)


def proc_alive(e):
	# same PID AND same start time (PIDs are reused)
	return alive(e["pid"]) and proc_start_time(e["pid"]) == e.get("lstart")


def proc_add(owner, pid, what, log=None, status=None, detached=None):
	if not alive(pid):
		sys.exit(f"pid {pid} is not running")
	os.makedirs(os.path.dirname(PROCS), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = [e for e in read_procs() if e["pid"] != pid or not proc_alive(e)]
		cmd = (ps(pid) or (0, ""))[1]
		procs.append({"pid": pid, "lstart": proc_start_time(pid), "owner": owner, "what": what, "cmd": cmd[:200],
		              "log": os.path.abspath(log) if log else None, "status": status, "added": time.strftime("%Y-%m-%d %H:%M:%S"),
		              "detached": is_detached(pid) if detached is None else bool(detached)})
		write_procs(procs)
	print(f"registered pid {pid} for {owner}: {what}")
	plugin_event("proc_add", pid=pid, owner=owner, what=what, log=os.path.abspath(log) if log else None, status=status,
	             log_path=os.path.abspath(log) if log else None, status_path=status)


def _same_agent(e, name, status, agent_id=None):
	"""Registry entry that is this agent: same name, same agent id, or (not done) same status file. Keeps agent-add idempotent when the
	Agent-tool hook registered it first (2026-12-03)."""
	if e.get("kind") != "agent":
		return False
	if e.get("agent") == name or (agent_id and e.get("agent_id") == agent_id) or (e.get("agent_id") and e.get("agent_id") == name):
		return True
	return bool(status) and not e.get("done") and _norm_status(e.get("status")) == _norm_status(status)


def _norm_status(p):
	if not p:
		return None
	return os.path.normpath(p if os.path.isabs(p) else os.path.join(REPO, p))


def agent_add(owner, name, what, status, agent_id=None, me=None, by=None, quiet=False, tasks=None):
	"""tasks (10.2.0): task numbers the agent works on; kept from an earlier entry of the same agent when not given."""
	me = me or session_pid()
	os.makedirs(os.path.dirname(PROCS), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		old = read_procs()
		prev = [e for e in old if _same_agent(e, name, status, agent_id)]
		procs = [e for e in old if not _same_agent(e, name, status, agent_id)]
		entry = {"kind": "agent", "agent": name, "pid": me, "lstart": proc_start_time(me), "owner": owner, "what": what,
		         "status": status, "added": time.strftime("%Y-%m-%d %H:%M:%S")}
		aid = agent_id or next((p.get("agent_id") for p in prev if p.get("agent_id")), None)
		if aid:
			entry["agent_id"] = aid
		if prev:
			entry["added"] = prev[0].get("added", entry["added"])
		if by:
			entry["by"] = by
		tl = list(tasks or []) or next((list(p["tasks"]) for p in prev if p.get("tasks")), [])
		if tl:
			entry["tasks"] = tl
		procs.append(entry)
		write_procs(procs)
	if not quiet:
		print(f"registered agent {name} of {owner} (session pid {me}): {what}" + (f" (replaced {len(prev)} earlier entry)" if prev else "")
		      + (" (tasks %s)" % ",".join("T%d" % n for n in tl) if tl else ""))
	payload = dict(agent=name, owner=owner, what=what, status=status, agent_id=entry.get("agent_id"), replaced=len(prev), status_path=status)
	if tl:
		payload["tasks"] = tl	# 10.2.0, only when linked (payload of unlinked agents unchanged)
	plugin_event("agent_add", **payload)


LEDGER = os.path.join(os.path.dirname(PROCS), "token-ledger.jsonl")	# one line per finished agent (user 2026-12-02: token ledger)


VERSION_FALLBACK = "10.0.0"


def kit_version():
	"""Contents of the VERSION file next to this script (or one folder up = kit checkout root), else the built-in fallback."""
	here = os.path.dirname(os.path.abspath(__file__))
	for p in (os.path.join(here, "VERSION"), os.path.join(here, "..", "VERSION")):
		try:
			with open(p, encoding="utf-8") as f:
				v = f.read().strip()
			if v:
				return v
		except Exception:
			pass
	return VERSION_FALLBACK


def run_stats(args, quiet=False):
	"""Run session-stats.py (same folder) with ARGS; returns its stdout. Best effort: never raises, never fails the caller.
	Not quiet: prints the output (prefixed lines `stats: ...`)."""
	try:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session-stats.py")
		r = subprocess.run([sys.executable, "-I", path] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90,
		                   env=dict(os.environ, CLAUDE_PROJECT_DIR=PROJECT, CLAUDE_MASTER_DIR=STATE))
		out = r.stdout.decode("utf-8", "replace")
	except Exception:
		return ""
	if not quiet and out.strip():
		print(out.rstrip())
	return out


def _agent_done_unlock_files(name):
	try:
		unlock_files(name, quiet=True)
	except Exception:
		pass


def agent_done(name, tokens=None, model=None, kind=None, task=None, seconds=None, duration_ms=None, files=None, plus=None, minus=None, assets=None):
	"""task (10.2.0): "N[,N]" task numbers; explicit wins, else the tasks of the registry entry (agent-add/brief --task). With known
	tokens or time, every linked task gets a "tokens" event in the tasks ledger (task_tokens_add). Time (10.2.0): --seconds /
	--duration-ms, else registration -> now of the registry entry. Model (10.2.0): the exact id is resolved when only an alias is given."""
	_agent_done_unlock_files(name)
	tasks = parse_tasks(task) if task else []
	if tokens is not None:
		tokens = parse_count(tokens)
	if seconds is not None:
		seconds = parse_seconds(seconds)
	elif duration_ms is not None:
		seconds = int(round(parse_count(duration_ms) / 1000.0))
	reg = []
	try:
		reg = [e for e in read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))]
	except Exception:
		pass
	if not tasks:
		tasks = next((list(e["tasks"]) for e in reversed(reg) if e.get("tasks")), [])
	if seconds is None:
		t0 = next((_epoch(e.get("added")) for e in reversed(reg) if not e.get("ended") and e.get("added")), None)
		if t0 is not None:
			seconds = max(int(time.time() - t0), 0)
	from_stats = False
	if tokens is None:	# 9.1.0: no --tokens -> take them from the session-stats ledger (best effort)
		try:
			ids = [e.get("agent_id") for e in read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id")) and e.get("agent_id")]
			run_stats(["record"], quiet=True)
			for key in ids + [name]:
				out = run_stats(["agent-tokens", str(key)], quiet=True).split()
				if len(out) >= 1 and out[0].isdigit():
					tokens, model, from_stats = int(out[0]), model or (out[1] if len(out) > 1 else None), True
					break
		except Exception:
			pass
	model_id = resolve_model_id(name, model) if (tokens is not None or tasks) else None
	if tokens is not None:
		row = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": name, "tokens": int(tokens), "model": model or "?", "kind": kind or "?"}
		if tasks:
			row["tasks"] = tasks	# 10.2.0: linked rows; rows without "tasks" are the unlinked agents of ledger-stats / tokens
		if seconds is not None:
			row["seconds"] = seconds	# 10.2.0
		if model_id and model_id != model:
			row["model_id"] = model_id	# 10.2.0
		os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
		with open(LEDGER, "a") as f:
			f.write(json.dumps(row) + "\n")
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		for e in procs:
			if e.get("kind") == "agent" and (e.get("agent") == name or e.get("agent_id") == name) and not e.get("ended"):
				e["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
				e["done"] = True
		write_procs(procs)
	print(f"agent {name} marked done" + (f" ({int(tokens):,} tokens{' from the stats ledger' if from_stats else ''}, {model or '?'}, {kind or '?'})" if tokens is not None else ""))
	payload = dict(agent=name, tokens=int(tokens) if tokens is not None else None, model=model, kind=kind, ledger_path=LEDGER)
	if tasks:
		payload["tasks"] = tasks	# 10.2.0, only when linked
	plugin_event("agent_done", **payload)
	if tasks:
		if tokens is None:
			print("tasks %s: no token count known (no --tokens, nothing in the stats ledger); add it with `master.py t-tokens %s TOKENS --agent %s`"
			      % (",".join("T%d" % n for n in tasks), ",".join(str(n) for n in tasks), name))
		if tokens is not None or seconds is not None:
			try:
				task_tokens_add(tasks, int(tokens) if tokens is not None else None, agent=name, model=model or model_id, agent_kind=kind,
				                strict=False, seconds=seconds)
			except SystemExit as ex:	# never fail agent-done over the tasks ledger
				print(f"WARNING: tokens not written to the tasks ledger: {ex}", file=sys.stderr)
		size = {k: int(parse_count(v)) for k, v in (("files", files), ("plus", plus), ("minus", minus), ("assets", assets)) if v is not None}
		if size:	# 10.2.0: change size goes to the first linked task (no split)
			try:
				item_event("t", tasks[0], "size", dict(size, agent=name))
			except SystemExit as ex:
				print(f"WARNING: change size not written to the tasks ledger: {ex}", file=sys.stderr)
	if os.environ.get("MASTER_NO_STATS") != "1":
		try:
			run_stats(["brief"])
		except Exception:
			pass
	try:
		build_hint()	# 9.6.0: last code agent done + build stale -> "compile now"
	except Exception:
		pass



def agent_state(e):
	"""RUNNING (owner session alive, not done), DONE, or ORPHANED (owner session gone before done)."""
	if e.get("done") or status_final(e.get("status")):
		return "DONE"
	return "RUNNING" if proc_alive(e) else "ORPHANED"


# ---- status-file driven state (2026-12-03 master kit: finished agents were left RUNNING/QUIET) ----
STATUS_FINAL = re.compile(r"^STATUS: (DONE|FAILED|PARTIAL)\b.*$")


def status_abspath(p):
	if not p:
		return None
	return p if os.path.isabs(p) else os.path.join(REPO, p)


def _status_lines(p, nbytes=16384):
	"""Last lines of a status file (reads only its tail)."""
	p = status_abspath(p)
	if not p:
		return []
	try:
		with open(p, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			return [l.rstrip() for l in f.read().decode("utf-8", "replace").splitlines()]
	except Exception:
		return []


def status_final(p):
	"""The `STATUS: DONE|FAILED ...` line when it is the LAST non-empty line of the status file, else None."""
	lines = [l for l in _status_lines(p) if l.strip()]
	if lines and STATUS_FINAL.match(lines[-1].strip()):
		return lines[-1].strip()
	return None


def status_last(p):
	"""Last `STATUS:` line, else last non-empty (log) line of the status file."""
	lines = [l.strip() for l in _status_lines(p) if l.strip()]
	st = [l for l in lines if l.startswith("STATUS:")]
	return (st[-1] if st else (lines[-1] if lines else "")) [:140]


def sync_status_done():
	"""Mark agents whose status file ends with `STATUS: DONE|FAILED` as done (like agent-done); returns the newly marked entries."""
	cand = [e for e in read_procs() if e.get("kind") == "agent" and not e.get("done") and not e.get("archived")
	        and status_final(e.get("status"))]
	if not cand:
		return []
	newly = []
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		for e in procs:
			if e.get("kind") == "agent" and not e.get("done") and not e.get("archived"):
				fin = status_final(e.get("status"))
				if fin:
					e["done"] = True
					e["ended"] = e.get("ended") or time.strftime("%Y-%m-%d %H:%M:%S")
					e["done_by"] = "status file"
					e["final"] = fin
					newly.append(e)
		write_procs(procs)
	return newly


def _skip_dirs():
	"""Top-level repo folders never looked into (TOOLING["skip_dirs"])."""
	return tuple(TOOLING.get("skip_dirs", ()))


def recent_files(e, n=3):
	"""Newest N files of an agent's work: tools/<job>/ (job = agent name and status-file stem) and repo files named in its status
	file. mtime only; no repo-wide walk; never walks TOOLING["skip_dirs"] (single files named in the status file are only stat-ed)."""
	jobs = {e.get("agent") or ""}
	if e.get("status"):
		jobs.add(os.path.splitext(os.path.basename(e["status"]))[0])
	files = set()
	for j in jobs:
		d = os.path.join(REPO, "tools", j)
		if j and os.path.isdir(d):
			k = 0
			for root, dirs, fs in os.walk(d):
				dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git")]
				for f in fs:
					files.add(os.path.join(root, f))
					k += 1
				if k > 2000:
					break
	text = "\n".join(_status_lines(e.get("status"), 65536))
	for m in list(re.finditer(r"(?<![\w/.~-])((?:[\w.-]+/)+[\w.-]+\.\w{1,10})\b", text))[:300]:
		rel = m.group(1)
		if rel.split("/", 1)[0] in _skip_dirs():
			continue
		p = os.path.join(REPO, rel)
		if os.path.isfile(p):
			files.add(p)
	st = status_abspath(e.get("status"))
	files.discard(st)
	try:	# only files changed since the agent was registered
		since = time.mktime(time.strptime(e.get("added", ""), "%Y-%m-%d %H:%M:%S"))
	except Exception:
		since = 0
	out = []
	for p in files:
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if t >= since:
			out.append((t, p))
	return [(t, os.path.relpath(p, REPO)) for t, p in sorted(out, reverse=True)[:n]]


def _ago(t):
	m = int((time.time() - t) / 60)
	return f"{m} min" if m < 120 else f"{m // 60} h"


def adopt(master):
	"""Master takes over every live registered process; prints them."""
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		live = []
		for e in procs:
			if e.get("kind") == "agent":
				if agent_state(e) != "DONE" and not e.get("archived"):
					live.append(e)
				continue
			if proc_alive(e):
				if e["owner"] != master:
					e.setdefault("adopted_from", []).append(e["owner"])
					e["owner"] = master
				live.append(e)
			else:
				e["ended"] = e.get("ended") or time.strftime("%Y-%m-%d %H:%M:%S")
		write_procs(procs)
	return live


def tail(path, n=2):
	try:
		with open(path, errors="replace") as f:
			return [l.rstrip()[:140] for l in f.readlines()[-n:]]
	except Exception:
		return []


def procs_list(show_all=False):
	for e in sync_status_done():
		print(f"agent {e['agent']} DONE (status file): {e.get('final')} -> master.py agent-done {e['agent']} --tokens N --model M --kind K (ledger)")
	procs = read_procs()
	if not procs:
		print("no registered processes")
	for e in procs:
		if e.get("archived") and not show_all:
			continue
		if e.get("kind") == "agent":
			st = agent_state(e)
			if st == "DONE" and not show_all:
				continue
			sp = status_abspath(e.get("status"))
			hint = " -> owner session gone: start a FRESH agent from its status file" if st == "ORPHANED" else ""
			if st == "RUNNING" and sp and os.path.exists(sp) and time.time() - os.path.getmtime(sp) > 3600:
				hint = " -> QUIET > 1 h: ask the owner session"
			if e.get("archived"):
				hint += f" [archived {e['archived']}]"
			mt = ""
			if sp and os.path.exists(sp):
				mt = f", status file updated {int((time.time() - os.path.getmtime(sp)) / 60)} min ago"
			print(f"agent {e['agent']} {st} owner {e['owner']} (session pid {e['pid']}){mt}: {e['what']}{hint}")
			if e.get("status"):
				print(f"    status file: {e['status']}")
			if st == "RUNNING":
				rf = recent_files(e)
				if rf:
					print("    recent: " + ", ".join(f"{p} ({_ago(t)} ago)" for t, p in rf))
			continue
		up = proc_alive(e)
		if not up and not show_all:
			continue
		state = "RUNNING" if up else f"ended {e.get('ended', '?')}"
		print(f"pid {e['pid']} {state} owner {e['owner']}{' (adopted from ' + ','.join(e['adopted_from']) + ')' if e.get('adopted_from') else ''}"
		      f"{' detached' if e.get('detached') else ' CHILD of a session (dies with it)'}: {e['what']}")
		for l in tail(e["log"]) if e.get("log") else []:
			print(f"    log| {l}")
		if e.get("status"):
			print(f"    status file: {e['status']}")
	handover_stale_line()


def status_all():
	"""One line per not-done, not-archived agent: name, state, status-file age, last STATUS line or last log line."""
	for e in sync_status_done():
		print(f"{e['agent']}: DONE (status file) | {e.get('final')}")
	rows = [e for e in read_procs() if e.get("kind") == "agent" and not e.get("archived") and agent_state(e) != "DONE"]
	unreg = unreg_lines()
	if not rows and not unreg:
		print("no running agents")
	for e in rows:
		st = agent_state(e)
		sp = status_abspath(e.get("status"))
		if sp and os.path.exists(sp):
			age = time.time() - os.path.getmtime(sp)
			if st == "RUNNING" and age > 3600:
				st = "QUIET"
			print(f"{e['agent']} {st} ({e['owner']}), status {_ago(os.path.getmtime(sp))} old | {status_last(e['status'])}")
		else:
			print(f"{e['agent']} {st} ({e['owner']}), no status file{' ' + e['status'] if e.get('status') else ''}")
	try:
		close_lines()	# 9.6.0: NO STATUS LINE files whose work is over -> close-status command
	except Exception:
		pass


_STATUS_ANY = re.compile(r"\bSTATUS: (DONE|FAILED|PARTIAL)\b")


def _looks_finished(p):
	"""Scan only (status_final stays strict): the last non-empty line, ignoring trailing `TOKENS:` lines (written by agent-done), names
	`STATUS: DONE|FAILED|PARTIAL` anywhere (agents sometimes write `...; STATUS: DONE`)."""
	lines = [l.strip() for l in _status_lines(p) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	return bool(lines) and (bool(_STATUS_ANY.search(lines[-1])) or _ends_with_report(lines))


_REPORT_LABELS = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")


def _ends_with_report(lines):
	"""T80: the tail is a complete 6-line report (DONE .. COST, in order, last non-empty line = COST) = the agent finished (old briefs)."""
	if not lines or not re.match(r"^\W*COST\W*:", lines[-1], re.I):
		return False
	i = len(_REPORT_LABELS) - 1
	for l in reversed(lines[-30:]):
		if re.match(r"^\W*%s\W*:" % _REPORT_LABELS[i], l, re.I):
			if i == 0:
				return True
			i -= 1
	return False


def unregistered_status_files(hours=24):
	"""9.3.0 (kit gap 1+2): agent status files (TOOLING["status_dir"]/*.md) changed in the last HOURS without a final
	`STATUS: DONE|FAILED ...` line and with no live registry entry: "UNREGISTERED" (no entry at all: an agent started without agent-add
	was invisible to claim/status-all) or "NO STATUS LINE" (the registry marks it done, the agent never wrote STATUS: died silently?).
	Returns [(path, mtime, quiet, kind)], newest first; quiet = not updated for over 1 h."""
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	entries = {}
	for e in read_procs():
		if e.get("kind") == "agent" and e.get("status"):
			entries.setdefault(_norm_status(e["status"]), []).append(e)
	now = time.time()
	out = []
	for p in glob.glob(os.path.join(sdir, "*.md")):
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > hours * 3600 or _looks_finished(p):
			continue
		es = entries.get(os.path.normpath(p), [])
		if any(not e.get("done") and not e.get("archived") for e in es):
			continue	# registered and not done: status-all shows it as RUNNING/QUIET/ORPHANED
		if es and all(e.get("archived") for e in es):
			continue
		out.append((p, t, now - t > 3600, "NO STATUS LINE" if es else "UNREGISTERED"))
	return sorted(out, key=lambda x: x[1], reverse=True)


def unreg_lines(claim_view=False):
	"""Print the unregistered / no-STATUS status files (status-all: one line each; claim: one summary line). Returns how many."""
	rows = unregistered_status_files()
	if not rows:
		return 0
	stem = lambda p: os.path.splitext(os.path.basename(p))[0]
	if claim_view:
		unreg = [stem(p) for p, t, q, k in rows if k == "UNREGISTERED"]
		nost = [stem(p) for p, t, q, k in rows if k != "UNREGISTERED"]
		quiet = [stem(p) for p, t, q, k in rows if q]
		print(f"UNREGISTERED: {len(unreg)} agent status file(s) changed in 24 h without a final STATUS line and not in the registry"
		      + (": " + ", ".join(unreg[:12]) + (" ..." if len(unreg) > 12 else "") if unreg else "")
		      + (f"; marked done but NO STATUS LINE: {', '.join(nost[:12])}" if nost else "")
		      + (f"; QUIET > 1 h: {', '.join(quiet[:12])}" if quiet else "") + " -> `master.py status-all`; register live ones with agent-add"
		      + (f"; after checking their results close the dead ones: `master.py archive {' '.join(nost[:12])}`" if nost else ""))
		return len(rows)
	for p, t, q, k in rows:
		rel = os.path.relpath(p, REPO).replace("\\", "/")
		how = (f"not in the registry: `master.py agent-add --from OWNER JOB \"what\" --status {rel}`" if k == "UNREGISTERED" else
		       "registry says done, but the agent never wrote its STATUS line: died silently? check its result, start a fresh agent if needed")
		print(f"{stem(p)} {'QUIET > 1 h ' if q else ''}{k} ({how}), status {_ago(t)} old | {status_last(p)}")
	return len(rows)


def load_warnings(skip_agent=None):
	"""9.3.0 (kit gap 5): WARNING lines on stderr when the 1-minute load is over TOOLING["max_load"] (default 12) or at least
	TOOLING["max_heavy_agents"] (default 4) registered agents are RUNNING (every RUNNING agent counts as heavy). Never blocks."""
	lim = float(TOOLING.get("max_load", 12))
	maxa = int(TOOLING.get("max_heavy_agents", 4))
	ld = load_1min()
	if ld is None:
		print("# load check: this OS has no load average (Windows): skipped", file=sys.stderr)
	elif ld > lim:
		print(f"WARNING: 1-minute load {ld:.1f} > {lim:g}: start no further heavy agent now (wait, or nice -n 20 + one heavy job)", file=sys.stderr)
	try:
		run = [e for e in read_procs() if e.get("kind") == "agent" and not e.get("archived") and e.get("agent") != skip_agent
		       and agent_state(e) == "RUNNING"]
	except Exception:
		run = []
	if len(run) >= maxa:
		print(f"WARNING: {len(run)} agents registered RUNNING (limit {maxa} heavy agents): "
		      + ", ".join(e.get("agent", "?") for e in run[:8]) + " -> wait for one to finish", file=sys.stderr)


def archive(names=(), before=None):
	"""Mark agents archived (kept in the registry; procs/status-all/proc-wait skip them, `procs --all` shows them).
	names: agent names/ids; before: archive every ORPHANED agent added before this date (YYYY-MM-DD[ HH:MM])."""
	stamp = time.strftime("%Y-%m-%d %H:%M:%S")
	done = []
	matched = set()
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		for e in procs:
			if e.get("kind") != "agent" or e.get("archived"):
				continue
			nm = e.get("agent", "")
			base = re.sub(r"-\d{8}$", "", nm)	# "job" also matches "job-YYYYMMDD"
			hit = nm in names or base in names or (e.get("agent_id") and e.get("agent_id") in names)
			if hit:
				matched.update(n for n in names if n in (nm, base, e.get("agent_id")))
			if not hit and before and e.get("added", "9999") < before and agent_state(e) == "ORPHANED":
				hit = True
			if hit:
				e["archived"] = stamp
				done.append(e["agent"])
		write_procs(procs)
	missing = [n for n in names if n not in matched]
	print(f"archived {len(done)} agent(s): {', '.join(done) or '-'}" + (f"; not found/already archived: {', '.join(missing)}" if missing else ""))


# ---- handover age (2026-12-03: handover rewrite was forgotten after big changes) ----
HANDOVER = PROTECTED_FILES[0] if PROTECTED_FILES else "docs/handover.md"
STALE_FILES, STALE_HOURS = 25, 3


def handover_age():
	"""(minutes since docs/handover.md changed, tracked files changed after it, untracked files changed after it) or None.
	Read-only git (GIT_OPTIONAL_LOCKS=0: no index refresh write)."""
	hp = os.path.join(REPO, HANDOVER)
	try:
		ht = os.path.getmtime(hp)
	except OSError:
		return None
	try:
		out = subprocess.run(["git", "-C", REPO, "status", "--porcelain=v1", "-z"], capture_output=True, text=True, timeout=30,
		                     env=dict(os.environ, GIT_OPTIONAL_LOCKS="0")).stdout
	except Exception:
		out = ""
	tracked = untracked = 0
	items = out.split("\0")
	i = 0
	while i < len(items):
		it = items[i]
		i += 1
		if len(it) < 4:
			continue
		code, path = it[:2], it[3:]
		if code[0] in "RC":
			i += 1	# -z: the rename source follows as its own item
		if "D" in code or (_skip_dirs() and path.startswith(_skip_dirs())):
			continue
		p = os.path.join(REPO, path)
		try:
			if os.path.getmtime(p) <= ht or path.rstrip("/") == HANDOVER:
				continue
		except OSError:
			continue
		if code == "??":
			untracked += 1
		else:
			tracked += 1
	return int((time.time() - ht) / 60), tracked, untracked


def handover_stale_line(always=False):
	try:
		a = handover_age()
	except Exception:
		return
	if not a:
		return
	mins, tracked, untracked = a
	plugin_event("handover_check", file=HANDOVER, handover_path=HANDOVER, minutes=mins, tracked=tracked, untracked=untracked,
	             stale=bool(tracked > STALE_FILES or mins > STALE_HOURS * 60))
	if tracked > STALE_FILES or mins > STALE_HOURS * 60:
		print(f"HANDOVER STALE: {HANDOVER} changed {mins} min ago, {tracked} tracked (+{untracked} untracked) files changed after it -> rewrite it")
	elif always:
		print(f"handover ok: {HANDOVER} changed {mins} min ago, {tracked} tracked (+{untracked} untracked) files changed after it")
	handover_size_line(always)


# ---- 9.7.0: handover size check + start-load meter (the handover is loaded into EVERY session and agent) ----
HANDOVER_LIMITS = {"max_lines": 60, "max_chars": 5000}
HANDOVER_LIMITS.update(CONFIG.get("handover", {}))


def handover_size_line(always=False):
	"""Warn when the handover file is over ~60 lines or ~5k chars (config "handover": {"max_lines", "max_chars"})."""
	try:
		txt = open(os.path.join(REPO, HANDOVER), encoding="utf-8", errors="replace").read()
	except OSError:
		return
	n, c = len(txt.splitlines()), len(txt)
	if n > HANDOVER_LIMITS["max_lines"] or c > HANDOVER_LIMITS["max_chars"]:
		print(f"HANDOVER TOO BIG: {HANDOVER} has {n} lines / {c} chars (limit {HANDOVER_LIMITS['max_lines']} lines / "
		      f"{HANDOVER_LIMITS['max_chars']} chars; it is loaded into every session and agent) -> rewrite it from {HANDOVER_TEMPLATE}, "
		      f"history goes to the topic docs / status files")
	elif always:
		print(f"handover size ok: {n} lines / {c} chars")


def _start_imports(path, seen, out):
	"""CLAUDE.md style chain: the file plus every line `@relative/path` (recursively)."""
	path = os.path.normpath(path)
	if path in seen or not os.path.isfile(path):
		return
	seen.add(path)
	out.append(path)
	try:
		lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
	except OSError:
		return
	for l in lines:
		m = re.match(r"^@(\S+)\s*$", l.strip())
		if m:
			_start_imports(os.path.join(os.path.dirname(path), os.path.expanduser(m.group(1))), seen, out)


def start_load():
	"""Characters / ~tokens (chars/4) of every file auto-loaded at session start, with a total. Config "start_load":
	{"files": [extra paths], "memory_index": path, "token_chars": 4}."""
	cfg = CONFIG.get("start_load", {})
	paths, seen = [], set()
	for f in ("CLAUDE.md", "GEMINI.md", "AGENTS.md"):
		_start_imports(os.path.join(REPO, f), seen, paths)
	for f in [HANDOVER, CONFIG.get("hard_rules_file", "docs/hard-rules.md")] + list(cfg.get("files", [])):
		_start_imports(os.path.join(REPO, f), seen, paths)
	for skill_root in (".claude", ".agents", ".gemini", ".codex"):
		for f in sorted(glob.glob(os.path.join(REPO, skill_root, "skills", "*", "SKILL.md"))):
			_start_imports(f, seen, paths)
	mem = cfg.get("memory_index") or os.path.join(os.path.expanduser("~"), ".claude", "projects", REPO.replace(os.sep, "-").replace(":", "-"), "memory", "MEMORY.md")
	_start_imports(os.path.expanduser(mem), seen, paths)
	per = int(cfg.get("token_chars", 4))
	total = 0
	rows = []
	for p in paths:
		c = len(open(p, encoding="utf-8", errors="replace").read())
		total += c
		rows.append((c, os.path.relpath(p, REPO) if p.startswith(REPO) else p))
	for c, name in sorted(rows, reverse=True):
		print(f"{c:8d} chars ~{c // per:6d} tokens  {name}")
	print(f"{total:8d} chars ~{total // per:6d} tokens  START LOAD TOTAL ({len(rows)} files; the master reads more: claim checklist, todo-open)")
	return total


def start_load_line():
	try:
		cfg = CONFIG.get("start_load", {})
		saved = sys.stdout
		import io
		sys.stdout = io.StringIO()
		try:
			total = start_load()
		finally:
			sys.stdout = saved
		print(f"start load: ~{total // int(cfg.get('token_chars', 4))} tokens in files loaded at session start -> master.py start-load")
	except Exception:
		pass


def proc_wait(pids):
	"""Block until one of the processes ends (default: all live registered ones); print which.
	9.9.0: start it with Bash run_in_background and timeout 7200000 (the harness stops a background command at its default 30 min limit).
	A SIGTERM (e.g. that limit) prints a re-arm hint and exits 143."""
	def _stopped(signum, frame):
		print("proc-wait stopped by a signal while work may still be running: re-arm: start proc-wait again "
		      "(Bash run_in_background, timeout 7200000)")
		sys.stdout.flush()
		os._exit(143)
	try:
		signal.signal(signal.SIGTERM, _stopped)
	except Exception:
		pass
	while True:
		newly = [e for e in sync_status_done() if not pids or e["pid"] in pids]
		if newly:
			for e in newly:
				print(f"AGENT {e['agent']} DONE (status file) ({e.get('owner')}): {e['what']} | {e.get('final')}")
				print(f"    -> read status file {e['status']}; master.py agent-done {e['agent']} --tokens N --model M --kind K")
				plugin_event("proc_end", kind="agent", pid=e.get("pid"), agent=e.get("agent"), owner=e.get("owner"), what=e.get("what"),
				             state="DONE", status=e.get("status"), final=e.get("final"), status_path=e.get("status"))
			return
		procs = read_procs()
		watch = [e for e in procs if (not pids or e["pid"] in pids) and not e.get("ended") and not e.get("archived")]
		ended = [e for e in watch if (agent_state(e) != "RUNNING" if e.get("kind") == "agent" else not proc_alive(e))]
		if pids and not watch:
			ended = [{"pid": p, "what": "(unregistered)", "owner": "?"} for p in pids if not alive(p)]
		if ended or not watch:
			with open(GUARD, "a+") as g:
				lock_ex(g)
				cur = read_procs()
				for e in cur:
					if e.get("kind") == "agent":
						if agent_state(e) == "ORPHANED" and not e.get("ended"):
							e["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
							e["orphaned"] = True
						continue
					if not proc_alive(e) and not e.get("ended"):
						e["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
				write_procs(cur)
			for e in ended:
				if e.get("kind") == "agent":
					print(f"AGENT {e['agent']} {agent_state(e)} ({e.get('owner')}): {e['what']}"
					      f"{' -> start a FRESH agent from its status file' if agent_state(e) == 'ORPHANED' else ''}")
				else:
					print(f"ENDED pid {e['pid']} ({e.get('owner')}): {e['what']}")
				for l in tail(e.get("log"), 5) if e.get("log") else []:
					print(f"    log| {l}")
				if e.get("status"):
					print(f"    -> read status file {e['status']}")
				ag = e.get("kind") == "agent"
				plugin_event("proc_end", kind="agent" if ag else "proc", pid=e.get("pid"), agent=e.get("agent"), owner=e.get("owner"),
				             what=e.get("what"), state=agent_state(e) if ag else "ENDED", status=e.get("status"), log=e.get("log"),
				             status_path=e.get("status"), log_path=e.get("log"))
			if not watch:
				print("nothing to watch (register processes/agents first, then start proc-wait again: re-arm)")
			return
		time.sleep(30)


def read_inbox():
	try:
		with open(INBOX) as f:
			posts = [json.loads(l) for l in f if l.strip()]
	except FileNotFoundError:
		posts = []
	try:
		with open(CURSOR) as f:
			cur = int(f.read().strip() or 0)
	except Exception:
		cur = 0
	return posts, cur


FILE_LOCKS = os.path.join(STATE, "file-locks.json")


def _norm_lock_path(p):
	ap = p if os.path.isabs(p) else os.path.join(REPO, p)
	ap = os.path.normpath(ap)
	if _under(ap, REPO):
		return os.path.relpath(ap, REPO).replace("\\", "/")
	return ap.replace("\\", "/")


def read_file_locks(prune=True):
	"""10.5.0: advisory file claim leases {rel_path: {owner, pid, since}}. Prunes dead PIDs."""
	try:
		with open(FILE_LOCKS, encoding="utf-8") as f:
			locks = json.load(f)
		if not isinstance(locks, dict):
			locks = {}
	except Exception:
		locks = {}
	if prune and locks:
		live = {k: v for k, v in locks.items() if not v.get("pid") or alive(v.get("pid"))}
		if len(live) != len(locks):
			def _prune():
				cur = read_file_locks(prune=False)
				write_file_locks({k: v for k, v in cur.items() if k in live or v != locks.get(k)})
			_with_file_locks_lease(_prune)
		return live
	return locks


def write_file_locks(locks):
	os.makedirs(os.path.dirname(FILE_LOCKS), exist_ok=True)
	tmp = FILE_LOCKS + ".tmp"
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(locks, f, indent=1)
	os.replace(tmp, FILE_LOCKS)


def _lock_files_locked(owner, paths, session_id=None):
	me = session_pid() or os.getppid()
	sid = session_id or P.env_session_ids(me).get("session_id") or ""
	locks = read_file_locks(prune=True)
	conflicts = []
	for raw_p in paths:
		rp = _norm_lock_path(raw_p)
		cur = locks.get(rp)
		same_holder = cur and cur.get("owner") == owner and (not sid or cur.get("session_id") == sid)
		if cur and not same_holder:
			if (sid and cur.get("session_id") and cur["session_id"] != sid) or (cur.get("pid") and cur.get("pid") != me):
				conflicts.append(f"{rp} (held by {cur.get('owner')} pid {cur.get('pid')})")
	if conflicts:
		sys.exit("file lock conflict: " + "; ".join(conflicts))
	now_s = time.strftime("%Y-%m-%d %H:%M:%S")
	for raw_p in paths:
		rp = _norm_lock_path(raw_p)
		rec = {"owner": owner, "pid": me, "since": now_s}
		if sid:
			rec["session_id"] = sid
		locks[rp] = rec
	write_file_locks(locks)
	print(f"locked {len(paths)} file(s) for {owner}")


def _unlock_files_locked(owner, paths=None, quiet=False):
	locks = read_file_locks(prune=True)
	if not locks:
		if not quiet:
			print("no file locks")
		return
	targets = {_norm_lock_path(p) for p in paths} if paths else None
	removed = 0
	for rp in list(locks.keys()):
		if locks[rp].get("owner") == owner and (targets is None or rp in targets):
			locks.pop(rp, None)
			removed += 1
	write_file_locks(locks)
	if not quiet:
		print(f"unlocked {removed} file(s) for {owner}")


_FILE_LOCKS_HELD = [0]


def _with_file_locks_lease(fn, *a, **k):
	"""10.8.0: the file-claim registry is read-modify-write: serialize it across processes with a heartbeat lease (re-entrant in-process)."""
	if _FILE_LOCKS_HELD[0] > 0:
		return fn(*a, **k)
	with lease(FILE_LOCKS + ".lease", 15, "file-locks", timeout=60):
		_FILE_LOCKS_HELD[0] += 1
		try:
			return fn(*a, **k)
		finally:
			_FILE_LOCKS_HELD[0] -= 1


def lock_files(owner, paths, session_id=None):
	return _with_file_locks_lease(_lock_files_locked, owner, paths, session_id)


def unlock_files(owner, paths=None, quiet=False):
	return _with_file_locks_lease(_unlock_files_locked, owner, paths, quiet)


def file_locks_list():
	locks = read_file_locks(prune=True)
	if not locks:
		print("no active file locks")
		return
	for rp, info in sorted(locks.items()):
		print(f"{rp}  owner={info.get('owner')}  pid={info.get('pid')}  since={info.get('since')}")


def post(sender, text, to=None):
	os.makedirs(os.path.dirname(INBOX), exist_ok=True)
	entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": sender, "pid": session_pid(), "text": text}
	ft = current_fence_token()
	if ft > 0:
		entry["fence"] = ft
	if to:
		entry["to"] = to
	with open(GUARD, "a+") as g:
		lock_ex(g)
		with open(INBOX, "a") as f:
			f.write(json.dumps(entry, ensure_ascii=False) + "\n")
		n = sum(1 for _ in open(INBOX))
	lock = live_lock()
	target = to or (lock_label(lock) if lock else "NONE")
	print(f"posted #{n}" + (f" (to {to})" if to else "") + f"; now message the same text to: {target}")
	plugin_event("inbox_post", n=n, sender=sender, text=text, master=(lock or {}).get("name"), inbox_path=INBOX)	# 10.1.0
	return n


def _inbox_own(e, lock):
	"""T80: a post written by the current master itself (its own name, from the master's own process) is never 'unread' for it.
	Other senders (dashboard, task-loop, agents) stay visible even when they share the session pid."""
	if not lock or owner_state(lock) != "alive" or not lock.get("name"):
		return False
	return e.get("from") == lock.get("name") and e.get("pid") == lock.get("pid") and lock.get("pid") == session_pid()


def inbox_collapse(unread, full=False, lock=None):
	"""T80: (own posts skipped, display lines). Repetitive posts (same text apart from task numbers, from the same sender) fold into one line."""
	own = [] if full else [i for i, e in unread if _inbox_own(e, lock)]
	rest = [(i, e) for i, e in unread if i not in own]
	groups = {}
	for i, e in rest:
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")))
		groups.setdefault(key, []).append((i, e))
	lines, done = [], set()
	for i, e in rest:
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")))
		g = groups[key]
		if full or len(g) < 3:
			to_tag = f" [to {e['to']}]" if e.get("to") else ""
			lines.append(f"#{i} {e['ts']} {e['from']}{to_tag}: {e['text']}")
		elif key not in done:
			done.add(key)
			ids = ",".join(re.findall(r"\bT\d+\b", " ".join(x["text"] for _, x in g))[:12])
			lines.append(f"#{g[0][0]}-#{g[-1][0]} {g[-1][1]['ts']} {e['from']}: \"{key[2][:80]}\" x{len(g)}" + (f" ({ids}{',...' if len(g) > 12 else ''})" if ids else ""))
	return len(own), lines


def inbox(recipient=None, full=False):
	posts, cur = read_inbox()
	unread = list(enumerate(posts[cur:], cur + 1))
	if recipient:
		unread = [(i, e) for i, e in unread if e.get("to") == recipient]
	own, lines = inbox_collapse(unread, full, read_lock())
	if not lines:
		print(f"inbox empty ({len(posts)} handled)" + (f" for {recipient}" if recipient else "") + (f"; {own} own post(s) skipped" if own else ""))
		return
	for l in lines:
		print(l)
	if own:
		print(f"({own} own post(s) skipped; inbox --full shows all)")
	print(msg("inbox_act", n=len(posts)))


def ack(n):
	os.makedirs(os.path.dirname(GUARD), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		owner = master_blocks(session_pid(), locked=True)
		if owner:
			sys.exit(f"BLOCKED (master lock): inbox ack is master-only. Master is {owner}.")
		posts, cur = read_inbox()
		n = max(cur, min(n, len(posts)))
		tmp = CURSOR + ".tmp." + str(os.getpid())
		with open(tmp, "w") as f:
			f.write(str(n))
		os.replace(tmp, CURSOR)
	print(f"handled up to #{n}; unread {len(posts) - n}")


def status():
	lock = read_lock()
	if not lock:
		print("no master lock")
		return
	state = owner_state(lock)
	label = {"alive": "ALIVE", "dead": "DEAD (lock void)", "unknown": "UNKNOWN (verify host access)"}[state]
	print(f"master: {lock.get('name')} pid {lock.get('pid')} since {lock.get('since')} {label} fence #{lock.get('fence_token', 0)}")
	for p in lock.get("previous", []):
		print(f"older: {p['name']} pid {p['pid']} {owner_state(p)}")
	me = session_pid()
	verified = state == "alive" and me == lock.get("pid") and not _owner_mismatch(lock, me)
	print(f"this session pid {me}: {'MASTER' if verified else 'not master'}")


REPO = PROJECT


def _under(path, root):
	a, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(root))
	return a == b or a.startswith(b.rstrip("/\\") + os.sep) or a.startswith(b.rstrip("/\\") + "/")


def repo_sessions():
	"""Live agent sessions (Claude, Gemini/Antigravity, GPT/Codex) working in this repo: [(age_seconds, pid)], youngest first."""
	found = []
	for r in proc_rows():
		if not is_agent_session_cmd(r["cmd"]):
			continue
		cwd = proc_cwd(r["pid"])
		if (cwd and _under(cwd, REPO)) or P.cmd_mentions_repo(r["cmd"], REPO):
			found.append((r["age"], r["pid"]))
	return sorted(found)


def live_lock(locked=False):
	"""The live master lock; with no live master, ELECT the youngest repo session (user 2026-12-01) and record it."""
	lock = read_lock()
	if lock and owner_state(lock) != "dead":
		return lock
	def _elect():
		lk = read_lock()
		if lk and owner_state(lk) != "dead":
			return lk
		sessions = repo_sessions()
		if not sessions:
			return None
		pid = sessions[0][1]
		start = proc_start_time(pid)
		if not start or start == "0":
			return {"name": "unverified election candidate", "pid": None}
		dead = [{"name": lk.get("name"), "pid": lk.get("pid"), "since": lk.get("since")}] if lk and lk.get("pid") else []
		fence = _next_fence_token(lk)
		lk = {"name": None, "pid": pid, "lstart": start, "fence_token": fence, "since": time.strftime("%Y-%m-%d %H:%M:%S"), "elected": True,
		      "previous": [p for p in (lk or {}).get("previous", []) if alive(p.get("pid")) and p.get("pid") != pid],
		      "dead": dead}
		write_lock(lk)
		return lk
	if locked:
		return _elect()
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		return _elect()


def lock_label(lock):
	return lock.get("name") or f"UNNAMED pid {lock['pid']} (elected youngest session; it must run `claim NAME`)"


def master_blocks(me, session_id=None, fence_token=None, locked=False):
	"""Return the master's label if a live master other than `me` exists, or if session_id/fence_token is stale."""
	lock = live_lock(locked=locked)
	if not lock:
		token = fence_token if fence_token is not None else os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if token is not None and str(token).strip():
			return "stale fence (no live master, claim before writing)"
		return None
	if owner_state(lock) != "alive":
		return "UNKNOWN (cannot verify master process, retry with host process access)"
	return _owner_mismatch(lock, me, session_id, fence_token)


def _owner_mismatch(lock, me, session_id=None, fence_token=None):
	"""Apply the same identity and fence checks to status and protected writes."""
	cur_fence = lock.get("fence_token")
	raw_ft = fence_token if fence_token is not None else os.environ.get("SESSION_MASTER_FENCE_TOKEN")
	if raw_ft is not None and str(raw_ft).strip() != "" and cur_fence is not None:
		try:
			if int(raw_ft) != int(cur_fence):
				return f"{lock_label(lock)} (stale fence #{raw_ft}, current #{cur_fence})"
		except (TypeError, ValueError):
			return f"{lock_label(lock)} (invalid fence token {raw_ft!r}, current #{cur_fence})"
	sid = session_id or os.environ.get("SESSION_MASTER_SESSION_ID")
	if lock.get("provider") == "gpt":
		sid = sid or os.environ.get("CODEX_SESSION_ID")
		thread = os.environ.get("CODEX_THREAD_ID")
		if thread and lock.get("thread_id") and thread != lock["thread_id"]:
			return f"{lock_label(lock)} (thread mismatch; fence #{cur_fence or 0})"
	if sid and lock.get("session_id") and str(sid) != str(lock["session_id"]):
		return f"{lock_label(lock)} (session_id mismatch; fence #{cur_fence or 0})"
	if lock["pid"] != me:
		return lock_label(lock)
	return None


def hook():
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0
	if not isinstance(raw, dict):
		return 0
	proto, data = P.normalize_hook_payload(raw)
	deny, allow = [], []
	try:	# 9.10.0: plugin hook_check decisions; a deny blocks for every session, deny wins over allow
		deny, allow = plugin_hook_checks(data)
	except Exception:
		pass
	if deny:
		return P.emit_pre_tool_result(proto, denied_reason="BLOCKED (plugin): " + "; ".join(deny))
	blocked = _hook_builtin_reason(data)
	if blocked:
		return P.emit_pre_tool_result(proto, denied_reason=blocked)
	default_dec = "allow"
	if proto == "antigravity" and data.get("raw_tool_name") == "run_command" and CONFIG.get("antigravity_shell_default"):
		default_dec = str(CONFIG["antigravity_shell_default"])
	return P.emit_pre_tool_result(proto, allow_reason=("plugin " + "; ".join(allow)) if allow else None, default_decision=default_dec)


def _hook_builtin_reason(data):
	tool = data.get("tool_name", "")
	inp = data.get("tool_input", {}) or {}
	reason = None
	if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
		path = inp.get("file_path", "") or inp.get("notebook_path", "")
		if path:
			rp = _norm_lock_path(path)
			flocks = read_file_locks(prune=True)
			fl = flocks.get(rp)
			me_fl = session_pid()
			hook_sid = str(data.get("session_id") or "")
			if fl:
				diff_sid = bool(fl.get("session_id") and hook_sid and fl["session_id"] != hook_sid)
				diff_pid = bool(fl.get("pid") and me_fl and fl["pid"] != me_fl)
				if diff_sid or diff_pid:
					return f"BLOCKED (file lock): {rp} is claimed by {fl.get('owner')} (pid {fl.get('pid')}). Coordinate via master.py post or unlock-files."
		if any(path.replace("\\", "/").endswith(p) for p in PROTECTED_FILES):	# Windows paths use backslashes
			reason = f"{path} is written only by the master session"
	elif tool == "Bash":
		cmd = inp.get("command", "")
		if any(p in cmd for p in PROTECTED_FILES) and WRITE_HINT.search(cmd):
			reason = msg("blocked_protected", file=next(p for p in PROTECTED_FILES if p in cmd))
		elif MAIN_CACHE_TOOLS and MAIN_CACHE_TOOLS.search(cmd) and not (PRIVATE_MARKER and PRIVATE_MARKER in cmd):
			custom = "blocked_master_only" in (CONFIG.get("messages") or {})
			reason = msg("blocked_master_only", marker=PRIVATE_MARKER) + (
				f" (allowed with {PRIVATE_MARKER} = your own build folder)" if PRIVATE_MARKER and not custom else "")
	if not reason:
		return None
	me = session_pid()
	owner = master_blocks(me, session_id=data.get("session_id"))
	if not owner:
		return None
	return (f"BLOCKED (master lock): {reason}. Master is {owner}. Send it what you need instead. "
	        + msg("blocked_rules"))


# ---- hooks (kit v7 / 10.4.0 multi-provider): both FAIL OPEN, never block, never error the tool call ----
AGENT_HOOK_EXEMPT = set(P.DEFAULT_EXEMPT_AGENT_TYPES)
def _status_res():
	"""(after 'Status file:', anywhere) regexes for <status_dir>/<job>.md in a brief (TOOLING["status_dir"])."""
	sd = re.escape(TOOLING.get("status_dir", "docs/agent-status").strip("/"))
	return (re.compile(r"[Ss]tatus file:?\s*`?((?:\S+/)?" + sd + r"/[\w.\-]+\.md)"), re.compile(r"((?:\S+/)?" + sd + r"/[\w.\-]+\.md)"))


def _find_agent_id(resp):
	"""Agent id from the Agent tool's response (shape not documented: search dict keys, then the text)."""
	if isinstance(resp, dict):
		for k in ("agentId", "agent_id", "agentID", "taskId", "task_id", "name"):
			v = resp.get(k)
			if isinstance(v, str) and v.strip():
				return v.strip()
		for v in resp.values():
			if isinstance(v, (dict, list)):
				r = _find_agent_id(v)
				if r:
					return r
	elif isinstance(resp, list):
		for v in resp:
			r = _find_agent_id(v)
			if r:
				return r
	elif isinstance(resp, str):
		m = re.search(r"agent[ _-]?id[\"'\s:=]+([\w-]{4,})", resp, re.I)
		if m:
			return m.group(1)
	return None


def session_owner_name(me):
	"""Session name for a claude PID from the master lock (master or one of its `previous`), else 'session-pid-N'."""
	lock = read_lock() or {}
	if lock.get("pid") == me and lock.get("name"):
		return lock["name"]
	for p in lock.get("previous", []) + lock.get("dead", []):
		if p.get("pid") == me and p.get("name"):
			return p["name"]
	return f"session-pid-{me}"


def agent_hook():
	"""PostToolUse hook on Agent/invoke_subagent: registers the started agent when its brief names a status file
	docs/agent-status/<job>.md. Name = <job>; agent id kept as agent_id. A sync agent that already completed is not registered."""
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if data.get("tool_name") != "Agent":
		P.emit_post_tool_noop(proto)
		return
	inp = data.get("tool_input") or {}
	if inp.get("subagent_type") in AGENT_HOOK_EXEMPT:
		P.emit_post_tool_noop(proto)
		return
	prompt = inp.get("prompt") or ""
	r_named, r_any = _status_res()
	m = r_named.search(prompt) or r_any.search(prompt)
	if not m:
		P.emit_post_tool_noop(proto)
		return
	status = m.group(1)
	if os.path.isabs(status) and _under(status, REPO):
		status = os.path.relpath(status, REPO).replace("\\", "/")
	resp = data.get("tool_response")
	if isinstance(resp, dict) and str(resp.get("status", "")).lower() in ("completed", "complete", "done"):
		P.emit_post_tool_noop(proto)
		return
	job = os.path.splitext(os.path.basename(status))[0]
	me = session_pid()
	agent_add(session_owner_name(me), job, (inp.get("description") or job)[:120], status, agent_id=_find_agent_id(resp), me=me,
	          by="agent-hook", quiet=True)
	if os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			caffeine(60, quiet=True)
		except Exception:
			pass
	P.emit_post_tool_noop(proto)


Q_REF = re.compile(r"\bQ\d+\b")


def _last_assistant_text(path, nbytes=262144):
	"""Text of the last assistant message with text in a Claude Code transcript (.jsonl); reads only the file's tail."""
	with open(path, "rb") as f:
		f.seek(0, 2)
		size = f.tell()
		f.seek(max(0, size - nbytes))
		lines = f.read().decode("utf-8", "replace").splitlines()
	for line in reversed(lines):
		try:
			e = json.loads(line)
		except Exception:
			continue
		if e.get("type") != "assistant":
			continue
		content = (e.get("message") or {}).get("content")
		if isinstance(content, str):
			return content
		texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
		if any(t.strip() for t in texts):
			return "\n".join(texts)
	return ""


def asks_unnumbered_question(text):
	"""True when the text has a question line (outside code blocks / quotes) and no Q<n> anywhere."""
	if not text or Q_REF.search(text):
		return False
	fence = False
	for line in text.splitlines():
		s = line.strip()
		if s.startswith("```"):
			fence = not fence
			continue
		if fence or s.startswith(">") or len(s) < 8:
			continue
		if s.rstrip("*_`) ").endswith("?"):
			return True
	return False


def stop_hook():
	"""Stop hook: the last assistant text asks the user something without a Q<n> -> reminder (the open-questions rule)."""
	raw = json.load(sys.stdin)
	proto, data = P.normalize_hook_payload(raw)
	if isinstance(data, dict):
		plugin_hook_event("stop", data)	# 10.1.0: observe-only plugin event, before the built-in reminder
	if data.get("stop_hook_active"):
		P.emit_stop_reminder(proto, None)
		return
	path = data.get("transcript_path")
	if not path or not os.path.exists(os.path.expanduser(path)):
		P.emit_stop_reminder(proto, None)
		return
	if asks_unnumbered_question(P.last_assistant_text(os.path.expanduser(path))):
		P.emit_stop_reminder(proto, msg("stop_hook"))
	else:
		P.emit_stop_reminder(proto, _stop_nudge_text(data), block=True)


def _stop_nudge_text(data):
	"""10.8.0: texts of the plugins' on_stop callbacks (fails open)."""
	import types
	ro = types.MappingProxyType(dict(data))
	texts = []
	for rec in _loaded_plugins():
		for f in rec["stop"]:
			try:
				t = _prompt_text(_plugin_call(rec, "on_stop", f, ro))
			except Exception:
				t = ""
			if t:
				texts.append(t)
	return "\n".join(texts) or None


# per-project settings of the v5 tooling region below; override in session-master-kit/session-master.json under "tooling" (see INSTRUCTIONS.md)
TOOLING = {
	"busy": [],	# processes that mean "a demo/dev server/long run is open": [{"exe": "java", "regex": "...", "game": true}, {"exe": "bash|sh", "arg": 1, "regex": "run-demos[.]sh$"}]
	"template": KIT_REL + "/templates/brief-template.md",	# 10.0.0: default = the kit folder's templates/
	"handover_template": KIT_REL + "/templates/handover-template.md",	# 10.0.0: named in the HANDOVER TOO BIG line
	"briefs_dir": KIT_REL + "/briefs",	# 9.4.0 brief files; 10.0.0 default = <kit folder>/briefs
	"brief_write": True,	# 10.0.0: False = `brief` prints the skeleton instead of writing briefs_dir/JOB.md
	"status_dir": "docs/agent-status",
	"questions_file": "docs/open-questions.md",
	"tasks_file": "docs/open-tasks.md",
	"skip_dirs": [],	# top-level folders never looked into (procs "recent:", handover-age), e.g. ["backup", "assets"]
	"max_load": 12,	# 9.3.0: brief/agent-add WARN when the 1-minute load is higher (no load average on Windows: skipped)
	"max_heavy_agents": 4,	# 9.3.0: brief/agent-add WARN when this many registered agents are RUNNING
	"agent_cache_dir": None,	# 9.6.0: folder with one work folder per agent job (keep-list shows which exist), e.g. "~/.cache/myproj/agents"
	"keep_days": 14,	# 9.6.0: keep-list reads status files changed in the last N days
	"close_scan_days": 14,	# 9.6.0: claim/status-all offer close-status for status files changed in the last N days
	"code_exts": None,	# 9.6.0: source extensions that make an agent a code agent (None = common languages)
	"build_check": None,	# 9.6.0: argv whose exit 1 = build stale, e.g. ["python3", "-I", "session-master-kit/build-stale.py", "--src", "src", "--out", "build"]
	"build_cmd": None,	# 9.6.0: how to compile, shown in the "compile now" hint
	"pitfalls": [
		"PITFALL: source edits go through the Edit tool (keeps line endings and exact bytes); scripted rewrites (python/sed) only for byte-safe data files: an inline rewrite once cut a wrong brace -> hundreds of compile errors.",
		"PITFALL: never wait for a process with `pgrep -f PATTERN` inside a `bash -c`/zsh command line: the waiting shell matches itself. Wait on a PID, or ask the master for `master.py after-demo`.",
		"Never open a visible window or demo; only the master shows things to the user.",
		"Never build into the shared output folder; only into your own.",
		"Prompts, rules and tools live in the repo, never only in ~/.cache, scratchpad or agent folders; new rules go into the matching docs HOW TO.",
		"Report exactly the 6 lines below (details in the status file); leave no processes running; tell the master which long processes you registered (master.py proc-add).",
	],
}
TOOLING.update(CONFIG.get("tooling", {}))
HANDOVER_TEMPLATE = TOOLING.get("handover_template") or KIT_REL + "/templates/handover-template.md"


# ==== session tooling v5 (GENERIC region; generic region of the session-master kit) ====
# after-demo queue, open-questions file, brief skeleton. Per-project settings come from the dict TOOLING defined above this region.
STATE_DIR = os.path.dirname(PROCS)
AFTER_Q = os.path.join(STATE_DIR, "after-demo-queue.json")
AFTER_SEQ = os.path.join(STATE_DIR, "after-demo.seq")
AFTER_LOG = os.path.join(STATE_DIR, "after-demo.log")
AFTER_DONE = os.path.join(STATE_DIR, "after-demo-done.jsonl")
AFTER_WATCH_LOCK = os.path.join(STATE_DIR, "after-demo-watcher.lock")


def _read_json(path, default):
	try:
		with open(path) as f:
			return json.load(f)
	except Exception:
		return default


def _write_json(path, data):
	tmp = path + ".tmp"
	os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
	with open(tmp, "w") as f:
		json.dump(data, f, indent=1)
	os.replace(tmp, path)


BUSY_RULES = json.loads(os.environ["AFTER_DEMO_BUSY"]) if os.environ.get("AFTER_DEMO_BUSY") else TOOLING.get("busy", [])	# env: tests only


def busy_matches(games_only=False):
	"""Live processes that mean 'a demo is open' (TOOLING['busy']: {exe, regex, arg?}). Matched HERE on parsed `ps` output, never by a
	pgrep pattern inside a shell command line: such a pattern matches the waiting shell itself (PITFALL 2026-12-02, deadlock)."""
	found = []
	flags = re.IGNORECASE if is_windows() else 0
	for r in proc_rows():
		if r["pid"] == os.getpid() or not r["cmd"]:
			continue
		toks = cmd_tokens(r["cmd"])
		if not toks:
			continue
		exe = exe_name(r["cmd"])
		for b in BUSY_RULES:
			if (games_only and not b.get("game")) or not re.fullmatch(b.get("exe", ".*"), exe, flags):
				continue
			arg = b.get("arg")
			text = " ".join(toks[1:]) if arg is None else (toks[arg] if len(toks) > arg else "")
			if re.search(b["regex"], text):
				found.append((r["pid"], r["cmd"][:110]))
				break
	return found


def _log(msg):
	with open(AFTER_LOG, "a") as f:
		f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")


def _watcher_running():
	fd = open(AFTER_WATCH_LOCK, "a+")
	try:
		if lock_try(fd):
			lock_un(fd)
			return False
		return True
	finally:
		fd.close()


def after_demo_add(cmd, pid=None, owner="master"):
	os.makedirs(STATE_DIR, exist_ok=True)
	if pid is not None and not alive(pid):
		sys.exit(f"pid {pid} is not running")
	with open(GUARD, "a+") as g:
		lock_ex(g)
		q = _read_json(AFTER_Q, [])
		try:
			seq = int(open(AFTER_SEQ).read().strip() or 0) + 1
		except Exception:
			seq = 1
		open(AFTER_SEQ, "w").write(str(seq))
		q.append({"id": seq, "cmd": cmd, "cwd": os.getcwd(), "pid": pid, "lstart": proc_start_time(pid) if pid else None,
		          "from": owner, "added": time.strftime("%Y-%m-%d %H:%M:%S")})
		_write_json(AFTER_Q, q)
		pos = len(q)
	spawned = None
	if not _watcher_running():
		# 9.3.0 (kit gap 4): DETACHED (new session, parent = init, own log), so it outlives the session that queued it; registered as
		# detached -> `claim` adopts it like other detached processes
		spawned = spawn_detached([sys.executable, "-I", os.path.abspath(__file__), "after-demo-watch"], AFTER_LOG)
		time.sleep(0.5)
		try:
			proc_add(owner, spawned, "after-demo queue watcher (runs queued commands when the open demo closes)", log=AFTER_LOG, detached=True)
		except SystemExit:
			pass
	wait = f"pid {pid} ends" if pid else "no demo is open (" + ("a demo is open now" if busy_matches() else "none open now: starts at once") + ")"
	print(f"queued #{seq} (position {pos}): {cmd!r}; runs when {wait}; log {AFTER_LOG}; watcher {'started DETACHED pid ' + str(spawned) if spawned else 'already running'}")
	plugin_event("after_demo_queued", id=seq, command=cmd, pid=pid, owner=owner, position=pos, log_path=AFTER_LOG,
	             queue_path=AFTER_Q)	# 10.1.0
	return seq


def after_demo_watch():
	"""Detached watcher: runs queued commands in order. Head entry waits for its PID, else for 'no demo open' for 2 polls in a row.
	No time limit. Ends when the queue is empty (the next `after-demo` starts a new one)."""
	poll = float(os.environ.get("AFTER_DEMO_POLL", "3"))
	wfd = open(AFTER_WATCH_LOCK, "a+")
	for _ in range(10):
		if lock_try(wfd):
			break
		time.sleep(0.3)
	else:
		return
	_log(f"watcher pid {os.getpid()} started")
	while True:
		with open(GUARD, "a+") as g:
			lock_ex(g)
			q = _read_json(AFTER_Q, [])
			if not q:
				lock_un(wfd)	# released under the guard: an add that comes later starts a new watcher
				wfd.close()
				_log("queue empty, watcher ends")
				return
			e = q[0]
		if e.get("pid"):
			while alive(e["pid"]) and proc_start_time(e["pid"]) == e.get("lstart"):
				time.sleep(poll)
		else:
			quiet = 0
			while quiet < 2:
				quiet = 0 if busy_matches() else quiet + 1
				time.sleep(poll)
		_log(f"#{e['id']} start: {e['cmd']}")
		cwd = e["cwd"] if os.path.isdir(e.get("cwd", "")) else REPO
		with open(AFTER_LOG, "a") as lf:
			rc = run_shell(e["cmd"], cwd, lf)
		_log(f"#{e['id']} finished rc={rc}")
		with open(GUARD, "a+") as g:
			lock_ex(g)
			q = [x for x in _read_json(AFTER_Q, []) if x["id"] != e["id"]]
			_write_json(AFTER_Q, q)
			with open(AFTER_DONE, "a") as f:
				f.write(json.dumps({"id": e["id"], "cmd": e["cmd"], "rc": rc, "finished": time.strftime("%Y-%m-%d %H:%M:%S")}) + "\n")
		plugin_event("after_demo_done", id=e["id"], command=e["cmd"], rc=rc, owner=e.get("from"), log_path=AFTER_LOG,
		             done_path=AFTER_DONE)	# 10.1.0 (in the detached watcher process)


def after_demo_list():
	q = _read_json(AFTER_Q, [])
	print(f"watcher: {'RUNNING' if _watcher_running() else 'not running'}; demo open now: {'YES ' + str(busy_matches()[:2]) if busy_matches() else 'no'}")
	for e in q:
		print(f"#{e['id']} (added {e['added']}, from {e['from']}) waits for {'pid ' + str(e['pid']) if e.get('pid') else 'no demo open'}: {e['cmd']}")
	if not q:
		print("queue empty")
	for l in tail(AFTER_LOG, 4):
		print(f"    log| {l}")


def after_demo_clear():
	with open(GUARD, "a+") as g:
		lock_ex(g)
		n = len(_read_json(AFTER_Q, []))
		_write_json(AFTER_Q, [])
	print(f"cleared {n} queued command(s) (a command already running continues)")


# ---- brief skeleton (user 2026-12-02: briefs written from the template by a script) ----
def _norm(s):
	return re.sub(r"[^a-z0-9]", "", s.lower())


def briefs_dir():
	"""tooling.briefs_dir (relative to the project), default <kit folder>/briefs (10.0.0; was tools/session-master/briefs)."""
	return TOOLING.get("briefs_dir") or KIT_REL + "/briefs"


def name_job_after_tasks(job, tasks):
	"""T85: sub-agents are named after the task numbers they serve: a job lacking a served task id gets them prefixed
	(t60-t63-JOB; lowercase, no duplicates); without tasks the job stays and a hint is printed."""
	if not tasks:
		print("# master.py brief: hint: link the tasks with --task N[,N] so the agent is named after them (e.g. t60-t63-%s)" % job, file=sys.stderr)
		return job
	missing = [n for n in dict.fromkeys(tasks) if not re.search(r"(?<![0-9a-z])t%d(?![0-9])" % n, job.lower())]
	if missing:
		job = "-".join("t%d" % n for n in missing) + "-" + job.lower()
		print("# master.py brief: agent named after its tasks: " + job, file=sys.stderr)
	return job


def brief(job, model="mid", board=None, owner=None, register=True, continues=None, tasks=None, provider=None, reason=None, repo=None):
	# Resolve relative tiers in the target provider, independent of the master session's model.
	provider = provider or session_provider() or P.env_provider_hint() or (read_lock() or {}).get("provider") or "claude"
	if provider not in P.PROVIDERS:
		sys.exit("Unknown provider: " + str(provider))
	settings = P.saved_settings(STATE, CONFIG)
	tiers = P.model_tiers(CONFIG, settings)
	requested = model.strip().lower() or "mid"
	model = P.resolve_model_tier(requested if requested in tiers[provider] else model, provider, CONFIG, settings)
	tier = requested if requested in ("top", "deep") else P.premium_tier(model, provider, tiers)
	if tier:
		reason = " ".join((reason or "").split())
		if not 20 <= len(reason) <= 500:
			sys.exit("--model fable needs --fable-reason or --model-reason (20–500 characters)" if "fable" in model.lower() else
			         "Top and deep sub-agents need --model-reason (20–500 characters)")
		if register and not tasks:
			sys.exit("Top and deep sub-agents need --task N[,N] for the justification")
		if register:
			# Check the whole group before writing. Use normal master-fenced ledger writes.
			ledger = _submod("ledger")
			known = {ev.get("id") for ev in ledger.ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "add"}
			if any(n not in known for n in tasks):
				sys.exit("Each top or deep sub-agent task must exist in the task ledger")
			ledger_append([{"kind": "t", "event": "model_reason", "id": n, "agent": job, "provider": provider,
			                "model": model, "tier": tier, "reason": reason} for n in tasks])
	job = name_job_after_tasks(job, tasks)	# T85
	tpl_path = os.path.join(REPO, TOOLING.get("template") or KIT_REL + "/templates/brief-template.md")
	text = open(tpl_path).read()
	m = re.search(r"(?s)```\n(.*?)\n```", text)
	if not m:
		sys.exit(f"no ``` block in {tpl_path}")
	b = m.group(1)
	if re.search(r"-\d{8}$", job):	# job already dated: no doubled date in the status file name
		b = b.replace("<job>-<yyyymmdd>", job)
	b = b.replace("<job>", job).replace("<yyyymmdd>", time.strftime("%Y%m%d"))
	if repo:	# T80: brief for work in ANOTHER repo/worktree; status file, registry and hard rules stay in this (coordination) project
		repo = os.path.abspath(os.path.expanduser(repo))
		if not os.path.isdir(repo):
			sys.exit(f"--repo {repo}: no such folder")
		b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(repo)} repo {repo} (work ONLY there; coordination project {REPO} holds the status file, registry and hard rules).")
		b = b.replace("Read docs/hard-rules.md first", f"Read {os.path.join(REPO, 'docs/hard-rules.md')} first", 1)
		b = b.replace("Status file: docs/agent-status/", f"Status file: {os.path.join(REPO, TOOLING.get('status_dir', 'docs/agent-status'))}/", 1)
	display = f"{model} (reason: {reason})" if tier else model
	b = re.sub(r"<(?:top \| sonnet \| haiku(?: \| fable)?|mid \| light \| top \| deep)>", lambda _m: display, b)
	# earlier status files of this job / board
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	toks = {_norm(job), _norm(job.split("-")[0])} | ({_norm(board)} if board else set())
	toks = {t for t in toks if len(t) >= 4}
	files = sorted((p for p in glob.glob(os.path.join(sdir, "*.md")) if any(t in _norm(os.path.basename(p)) for t in toks)),
	               key=os.path.getmtime, reverse=True)[:15]
	# 9.4.0 (2026-12-08: a name match put an unrelated job first and missed the job being continued): --continues JOB puts that
	# job's status file first
	for c in reversed([x for x in (continues or "").split(",") if x]):
		cp = os.path.join(sdir, c if c.endswith(".md") else c + ".md")
		if not os.path.exists(cp):
			sys.exit(f"--continues {c}: no status file {os.path.relpath(cp, REPO)}")
		files = [cp] + [p for p in files if os.path.normpath(p) != os.path.normpath(cp)]
	earlier = ("; earlier status files of this job/board (newest first, read the newest 2-3): " +
	           ", ".join(os.path.relpath(p, REPO) for p in files)) if files else "; no earlier status file found for this job/board"
	b = re.sub(r"(?m)^(   Then read: .*)$", lambda mm: mm.group(1).rstrip().rstrip(".") + earlier + ".", b, count=1)
	if board and TOOLING.get("install_board_line"):
		b = re.sub(r"(?m)^5\. INSTALL:.*$", lambda mm: TOOLING["install_board_line"].format(board=board, job=job), b, count=1)
	pit = [] if repo else list(TOOLING.get("pitfalls", [])) + plugin_lines("pitfalls", job, model, board, prefix=False)	# 9.10.0: + plugin pitfalls; T80: none for --repo
	if pit:
		extra = "\n   PITFALLS (filled by master.py brief):\n" + "\n".join("   - " + p for p in pit) + "\n"
		b = re.sub(r"(?m)^7\. REPORT:", lambda mm: extra.lstrip("\n") + "\n7. REPORT:", b, count=1)
	left = sorted(set(re.findall(r"<[^<>\n]{2,60}>", b)))
	# 9.4.0 (2026-12-08: the skeleton was only printed, the master retyped the whole brief): write it to the briefs dir, so the
	# master only edits sections 1-4 in place; an existing brief is never overwritten
	bdir = os.path.join(REPO, briefs_dir())
	bpath = os.path.join(bdir, job + ".md")
	if not TOOLING.get("brief_write", True):	# 10.0.0: tooling.brief_write false = print only (the master saves/edits it)
		print(b)
		print(f"\n# master.py brief: {msg('brief_fill')}; placeholders left: {len(left)}", file=sys.stderr)
	else:
		if os.path.exists(bpath):
			print(b)
			print(f"\n# master.py brief: {os.path.relpath(bpath, REPO)} already exists: NOT overwritten (skeleton printed above)", file=sys.stderr)
		else:
			os.makedirs(bdir, exist_ok=True)
			with open(bpath, "w") as f:
				f.write(b + "\n")
			print(f"# master.py brief: skeleton written to {os.path.relpath(bpath, REPO)}")
			plugin_event("brief_written", job=job, model=model, board=board or "", placeholders=len(left), brief_path=bpath)	# 10.1.0
		print(f"# master.py brief: {msg('brief_fill')} in that file; "
		      f"placeholders left: {len(left)} (`master.py brief-check {job}` before starting the agent)", file=sys.stderr)
	if not register:
		return
	# 9.3.0 (kit gap 1): register the agent now, so a forgotten agent-add cannot hide it (the Agent-tool hook later merges into this
	# entry through the same status file)
	r_named, r_any = _status_res()
	sm = r_named.search(b) or r_any.search(b)
	status = sm.group(1) if sm else os.path.join(TOOLING.get("status_dir", "docs/agent-status"), job + ".md").replace("\\", "/")
	owner = owner or (read_lock() or {}).get("name") or "master"
	load_warnings(skip_agent=job)
	try:
		agent_add(owner, job, f"brief {job} (registered by master.py brief, model {model})", status, quiet=True, tasks=tasks)
		print(f"# master.py brief: registered agent {job} (owner {owner}, status file {status}"
		      + (", tasks " + ",".join("T%d" % n for n in tasks) if tasks else "") + f"); `agent-done {job}` when it finishes", file=sys.stderr)
	except Exception as ex:
		print(f"# master.py brief: could not register {job} ({ex}): run agent-add by hand", file=sys.stderr)


def brief_check(job):
	"""9.4.0: exit 1 while the brief file still has template placeholders (<...>), so an agent is never started on a half-filled brief."""
	bpath = os.path.join(REPO, briefs_dir(), job + ".md")
	if not os.path.exists(bpath):
		sys.exit(f"no brief {os.path.relpath(bpath, REPO)}: run `master.py brief {job}` first")
	# T80: only the skeleton's own tokens count (an email in angle brackets in a trailer line is not a placeholder)
	try:
		tpl = re.search(r"(?s)```\n(.*?)\n```", open(os.path.join(REPO, TOOLING.get("template") or KIT_REL + "/templates/brief-template.md")).read()).group(1)
		own = set(re.findall(r"<[^<>\n]{2,60}>", tpl)) | {"<job>", "<yyyymmdd>"}
	except Exception:
		own = None
	left = sorted(t for t in set(re.findall(r"<[^<>\n]{2,60}>", open(bpath).read())) if own is None or t in own)
	if left:
		print(f"{os.path.relpath(bpath, REPO)}: {len(left)} placeholder(s) left: " + ", ".join(left[:10]))
		sys.exit(1)
	print(f"{os.path.relpath(bpath, REPO)}: OK (no placeholders)")


# ---- 9.6.0 (2026-12-08): keep-list, close-status, build hints, option questions with a default, context-cap check ----
_JOB_DATED = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*?-20\d{6}\b")


def _job_key(name):
	"""Job name without a trailing -YYYYMMDD (a cache folder `foo` and a status file `foo-20261208` are the same job)."""
	return re.sub(r"-20\d{6}$", "", os.path.basename(str(name)).rstrip("/"))


def _agent_cache_dir():
	d = TOOLING.get("agent_cache_dir")
	return os.path.expanduser(d) if d else None


def keep_jobs():
	"""9.6.0. Jobs whose work files must
	survive any cleanup -> {job: [reasons]}:
	  - every job named in an OPEN question of the questions file (dated names like foo-20261208, also inside paths; undated names of
	    known jobs = status files and agent cache folders, as whole words);
	  - every job whose status file (changed in the last TOOLING["keep_days"] days, default 14) says in its last 15 lines
	    TOOLING["keep_patterns"] (default: NOT installed / ready to install / waiting)."""
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	known = {os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(sdir, "*.md"))}
	cd = _agent_cache_dir()
	if cd and os.path.isdir(cd):
		known |= {n for n in os.listdir(cd) if os.path.isdir(os.path.join(cd, n))}
	keep = {}
	try:
		opn = q_load()[1]
	except Exception:
		opn = []
	for e in opn:
		qn = "Q%d" % q_num(e)
		names = set(_JOB_DATED.findall(e))
		names |= {k for k in known if len(_job_key(k)) >= 8 and "-" in k and re.search(r"(?<![\w-])" + re.escape(k) + r"(?![\w-])", e)}
		for n in names:
			r = keep.setdefault(n, [])
			if "open " + qn not in r:
				r.append("open " + qn)
	pat = re.compile(TOOLING.get("keep_patterns", r"\bnot installed\b|\bready to install\b|\bwaiting\b"), re.I)
	days = float(TOOLING.get("keep_days", 14))
	now = time.time()
	for p in glob.glob(os.path.join(sdir, "*.md")):
		try:
			if now - os.path.getmtime(p) > days * 86400:
				continue
		except OSError:
			continue
		lines = [l.strip() for l in _status_lines(p) if l.strip()][-15:]
		hit = next((m.group(0) for m in (pat.search(l) for l in lines) if m), None)
		if hit:
			keep.setdefault(os.path.splitext(os.path.basename(p))[0], []).append('status says "%s"' % hit)
	return keep


def keep_match(name, keep=None):
	"""Reasons to keep a folder/job NAME (dated or not), [] = not kept. For cleanup tools: never delete when this is not empty."""
	keep = keep_jobs() if keep is None else keep
	k = _job_key(name)
	return [r for j, rs in sorted(keep.items()) if j == name or _job_key(j) == k for r in rs]


def keep_list(names_only=False):
	keep = keep_jobs()
	if not keep:
		print("keep-list: nothing (no open question names a job, no status file says NOT installed/ready to install/waiting)")
		return
	cd = _agent_cache_dir()
	for j in sorted(keep):
		if names_only:
			print(j)
			continue
		cache = ""
		if cd:
			hits = [n for n in (os.listdir(cd) if os.path.isdir(cd) else []) if n == j or _job_key(n) == _job_key(j)]
			cache = " | cache: " + (", ".join(hits) if hits else "none")
		print("%-45s keep (%s)%s" % (j, "; ".join(keep[j]), cache))
	print("# cleanup tools must not delete these (they import keep_match() from master.py or read `master.py keep-list --names`)",
	      file=sys.stderr)


def close_status(job, reason):
	"""9.6.0: close a status file whose agent never wrote its final line: append a dated line + `STATUS: DONE`."""
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	p = job if os.path.isfile(job) else os.path.join(sdir, job + ".md")
	if not os.path.isfile(p):
		sys.exit("close-status: no status file %s" % os.path.relpath(p, REPO))
	if _looks_finished(p):
		print("close-status: %s already ends with a STATUS line: unchanged" % os.path.relpath(p, REPO))
		return
	with open(p, "rb") as f:
		raw = f.read()
	nl = "\r\n" if b"\r\n" in raw else "\n"
	lead = "" if not raw or raw.endswith(b"\n") else nl
	with open(p, "a", encoding="utf-8", newline="") as f:
		f.write(lead + "- %s closed by the master (close-status): %s%sSTATUS: DONE%s" % (time.strftime("%Y-%m-%d %H:%M"), reason, nl, nl))
	print("closed %s (STATUS: DONE)" % os.path.relpath(p, REPO))


_OLD_FINAL = re.compile(r"(?i)\bstatus:?\s*\**\s*(done|failed|partial)\b")


def close_candidates(days=None):
	"""9.6.0. Status files changed in the last
	TOOLING["close_scan_days"] days (default 14) without a final STATUS line and without a RUNNING registry entry, where the work
	looks over: a DONE task in the tasks file names the job, or the file has been quiet for over 24 h. -> [(job, path, [why])]."""
	days = float(TOOLING.get("close_scan_days", 14)) if days is None else days
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	entries = {}
	for e in read_procs():
		if e.get("kind") == "agent" and e.get("status"):
			entries.setdefault(_norm_status(e["status"]), []).append(e)
	try:
		done = t_load()[2]
	except Exception:
		done = []
	now = time.time()
	out = []
	for p in glob.glob(os.path.join(sdir, "*.md")):
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > days * 86400 or _looks_finished(p):
			continue
		tail = [l.strip() for l in _status_lines(p) if l.strip()][-3:]
		if any(_OLD_FINAL.search(l) for l in tail):
			continue	# older files end with "Status: DONE" / "## Status: DONE ..." (before the STATUS: rule): finished
		es = entries.get(os.path.normpath(p), [])
		if any(not e.get("archived") and agent_state(e) == "RUNNING" for e in es):
			continue
		if es and all(e.get("archived") for e in es):
			continue
		job = os.path.splitext(os.path.basename(p))[0]
		why = []
		for e in done:
			if re.search(r"(?<![\w-])(" + re.escape(job) + "|" + re.escape(_job_key(job)) + r")(?![\w-])", e) and len(_job_key(job)) >= 6:
				why.append("T%d done" % t_num(e))
		if now - t > 86400:
			why.append("quiet %d h" % ((now - t) // 3600))
		if why:
			out.append((job, p, why))
	return sorted(out, key=lambda x: os.path.getmtime(x[1]), reverse=True)


def _nag_once(rows, hours=24):
	"""T80: rows [(job, ...)] not announced in the last HOURS; records the announcement in STATE/close-nag.json (best effort)."""
	path = os.path.join(STATE, "close-nag.json")
	try:
		seen = json.load(open(path))
	except Exception:
		seen = {}
	now = time.time()
	fresh = [r for r in rows if now - seen.get(r[0], 0) > hours * 3600]
	if fresh:
		for r in fresh:
			seen[r[0]] = now
		try:
			os.makedirs(STATE, exist_ok=True)
			json.dump({k: v for k, v in seen.items() if now - v < 7 * 86400}, open(path, "w"))
		except Exception:
			pass
	return fresh


def close_auto(dry=False):
	"""T80: close-status --auto: close every candidate whose task is done or whose last line starts a report label (DONE:/CHECKS:/.../COST:)."""
	n = 0
	for j, p, w in close_candidates():
		last = [l.strip() for l in _status_lines(p) if l.strip()][-1:] or [""]
		if not (any(x.endswith("done") for x in w) or re.match(r"^\W*(%s)\W*:" % "|".join(_REPORT_LABELS), last[0], re.I)):
			continue
		if dry:
			print("would close %s (%s)" % (j, ", ".join(w)))
		else:
			close_status(j, "auto-closed: work over (task done or report written)")
		n += 1
	print("%s %d status file(s)" % ("would close" if dry else "closed", n))
	return n


def close_lines(claim_view=False, show=None):
	"""claim: one summary line; status-all: one line per file (newest TOOLING["close_show"], default 10); close-status --list: all."""
	rows = close_candidates()
	if not rows:
		return 0
	if claim_view:
		rows = _nag_once(rows)	# T80: each file is announced once per 24 h
		if not rows:
			return 0
		print("NO STATUS LINE but over: %d status file(s) (T-task done or quiet > 24 h); look at the end of each, then e.g. %s"
		      % (len(rows), " | ".join('master.py close-status %s "why"' % j for j, p, w in rows[:3]))
		      + (" ... (all: master.py close-status --list; close them all: close-status --all \"why\")" if len(rows) > 3 else ""))
		return len(rows)
	show = int(TOOLING.get("close_show", 10)) if show is None else show
	for j, p, w in rows[:show]:
		print('%s NO STATUS LINE (%s) | %s -> master.py close-status %s "reason"' % (j, ", ".join(w), status_last(p)[:90], j))
	if len(rows) > show:
		print("... %d more status files without a STATUS line whose work looks over: master.py close-status --list" % (len(rows) - show))
	return len(rows)


def close_all(reason, min_hours=24.0, dry=False):
	"""9.7.0: close-status for every close_candidates() row not updated for MIN_HOURS or more. Returns how many."""
	now = time.time()
	n = 0
	for j, p, w in close_candidates():
		if now - os.path.getmtime(p) < min_hours * 3600:
			continue
		if dry:
			print("would close %s (%s)" % (j, ", ".join(w)))
		else:
			close_status(j, reason)
		n += 1
	print("%s %d status file(s)" % ("would close" if dry else "closed", n))
	return n


_CODE_EXTS = (".java", ".kt", ".scala", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".cs", ".c", ".cpp", ".h", ".hpp", ".swift", ".m", ".py")


def _agent_texts(e):
	out = []
	paths = [status_abspath(e.get("status"))]
	bd = briefs_dir()
	if bd and e.get("agent"):
		paths.append(os.path.join(REPO, bd, e["agent"] + ".md"))
	for p in paths:
		try:
			with open(p, encoding="utf-8", errors="replace") as f:
				out.append(f.read()[-200000:])
		except Exception:
			pass
	return "\n".join(out)


def code_agents(paths=()):
	"""9.6.0. RUNNING agents whose status file or brief
	names one of PATHS (file name or class name) -> (agent, "touch", names); other RUNNING agents that name any source file with a
	TOOLING["code_exts"] extension -> (agent, "code", names)."""
	exts = tuple(TOOLING.get("code_exts") or _CODE_EXTS)
	ext_re = re.compile(r"[\w$-]+(?:%s)(?![\w])" % "|".join(re.escape(x) for x in exts))
	names = set()
	for p in paths:
		b = os.path.basename(p)
		names.add(b)
		if len(os.path.splitext(b)[0]) >= 6:
			names.add(os.path.splitext(b)[0])
	out = []
	for e in read_procs():
		if e.get("kind") != "agent" or e.get("archived") or agent_state(e) != "RUNNING":
			continue
		txt = _agent_texts(e)
		hit = sorted(n for n in names if re.search(r"(?<![\w$])" + re.escape(n) + r"(?![\w$])", txt))
		if hit:
			out.append((e.get("agent", "?"), "touch", hit[:5]))
		else:
			code = sorted(set(ext_re.findall(txt)))
			if code:
				out.append((e.get("agent", "?"), "code", code[:3]))
	return out


def build_hint():
	"""After agent-done / claim: no code agent RUNNING and the build check (TOOLING["build_check"], argv run in the project) says
	stale (exit 1) -> one line "compile now". Silent when not configured, fresh, a code agent still runs, or MASTER_NO_BUILD_CHECK=1."""
	cmd = TOOLING.get("build_check")
	if not cmd or os.environ.get("MASTER_NO_BUILD_CHECK") == "1":
		return
	run = code_agents()
	if run:
		print("build: not checked, code agent(s) still RUNNING: %s (compile the main build when the last one finishes)"
		      % ", ".join(a for a, k, n in run[:5]))
		return
	try:	# 9.7.0: an agent nobody registered is invisible to code_agents(); a fresh UNREGISTERED status file may be one editing code
		active = [os.path.splitext(os.path.basename(p))[0] for p, t, quiet, k in unregistered_status_files()
		          if k == "UNREGISTERED" and not quiet]
	except Exception:
		active = []
	if active:
		print("build: not checked, UNREGISTERED agent status file(s) updated in the last hour: %s (agent-add them, or wait until they "
		      "end with STATUS:, then compile)" % ", ".join(active[:5]))
		return
	try:
		r = subprocess.run(list(cmd), cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
	except Exception as ex:
		print("build: check failed to run (%s)" % ex)
		return
	if r.returncode == 1:
		first = (r.stdout.decode("utf-8", "replace").strip().splitlines() or ["stale"])[0][:160]
		print("BUILD STALE and no code agent RUNNING -> compile the main build now (%s) | %s" % (TOOLING.get("build_cmd") or "your build", first))


def context_cap_installed():
	"""9.6.0: True when a settings file names context-cap-hook.py (the hook is opt-in)."""
	for f in (os.path.join(REPO, ".claude", "settings.json"), os.path.join(REPO, ".claude", "settings.local.json"),
	          os.path.expanduser("~/.claude/settings.json")):
		try:
			with open(f, encoding="utf-8") as fh:
				if "context-cap-hook" in fh.read():
					return True
		except Exception:
			pass
	return False


def context_cap_off():
	"""9.8.0: True when the project config switches the cap off on purpose ("context_cap": false or {"enabled": false})."""
	c = CONFIG.get("context_cap")
	if c is False or (isinstance(c, dict) and c.get("enabled") is False):
		return True
	h = CONFIG.get("context_cap_hook")	# 9.9.0: "off" (also false / "false" / "no" / "disabled") = no cap on purpose
	return h is False or str(h).strip().lower() in ("off", "false", "no", "disabled")


def context_cap_line():
	if context_cap_off():
		return
	if session_provider() not in (None, "claude"):	# T80: only Claude Code has the context-cap hook example; no nag for codex/gemini/... sessions
		return
	if not context_cap_installed():
		print("CONTEXT CAP hook NOT installed (no context-cap-hook.py in .claude/settings*.json): sub-agents are never told to finish "
		      "at the cap; merge hooks-examples/claude.settings.context-cap.example.json of the kit into .claude/settings.json")


def lessons_claim_lines():
	"""claim: 9.6.0 lines (each best effort)."""
	for fn in (lambda: close_lines(claim_view=True), context_cap_line, build_hint, ledger_hint):
		try:
			fn()
		except Exception:
			pass


_Q_OPT = re.compile(r"\(([a-e])\)\s*(.+?)(?=\s*[;,.]?\s*\([a-e]\)\s|$)", re.S)


def q_options(text):
	"""{letter: option text} from "(a) ... (b) ..." in a question (first line of each option, max 70 chars)."""
	out = {}
	for m in _Q_OPT.finditer(text or ""):
		if m.group(1) not in out:
			out[m.group(1)] = m.group(2).strip().rstrip(";,.")[:70]
	return out if len(out) >= 2 else {}


def q_default(e):
	m = re.search(r"(?m)^- Default \(OK =\): (.*)$", e)
	return m.group(1).strip() if m else ""


def q_ok(e):
	"""9.6.0: what a bare OK means for this question."""
	d = q_default(e)
	if d:
		return "OK = " + d
	if q_options(q_field(e, "Question")):
		return "OK = ? (options, no default: ask for the letter)"
	return ""


def q_note(nums):
	"""Short text for a demo turn log: per question its options and what OK means."""
	head, opn, ans = q_load()
	parts, evs = [], []
	for n in nums:
		e = next((x for x in opn if q_num(x) == n), None)
		if not e:
			continue
		o = q_options(q_field(e, "Question"))
		d = q_default(e)
		letters = "/".join("(%s)" % k for k in sorted(o))
		part = ""
		if d:
			part = "Q%d %sOK = %s" % (n, letters + "; " if letters else "", d)
		elif letters:
			part = "Q%d %s: say the letter" % (n, letters)
		if part:
			parts.append(part)
			evs.append({"kind": "q", "id": n, "event": "note", "text": part})
	print(" | ".join(parts))
	if evs and ledger_mode():
		try:
			ledger_append(evs)
		except SystemExit:
			pass	# a non-master session may print the note; only the master records it


def _opt(args, name, default=None):
	if name in args:
		i = args.index(name)
		if i + 1 >= len(args):
			sys.exit("missing value for " + name)
		v = args[i + 1]
		del args[i:i + 2]
		return v
	return default


CAFFEINE = os.path.join(STATE_DIR, "caffeine.json")
# commands that mean "work is going on": each one keeps the Mac awake for the next hour (user 2026-12-02: "Start caffeine for next
# hour when any action is required"; "master session manages caffeine")
CAFFEINE_ACTIONS = ("claim", "agent-add", "proc-add", "after-demo", "brief", "proc-wait", "post")


def caffeine(minutes=60, quiet=False):
	"""(Re)start ONE detached keep-awake process owned by the master for MINUTES from now (0 = stop). macOS: `caffeinate -dimsu`;
	Linux: `systemd-inhibit --what=idle:sleep sleep`; Windows: a Python child calling SetThreadExecutionState; no tool = no-op.
	Never shortens a longer keep-awake the master already holds."""
	argv = keepawake_argv(max(1, int(minutes * 60)))
	if not argv:
		return
	st = _read_json(CAFFEINE, {})
	pid, until = st.get("pid"), st.get("until", 0)
	running = keepawake_alive(pid)
	want = time.time() + minutes * 60
	if minutes and running and until >= want - 120:	# already covers the next MINUTES (2 min slack: no restart on every call)
		return
	if running:
		try:
			terminate(pid)
		except Exception:
			pass
	if not minutes:
		_write_json(CAFFEINE, {})
		if not quiet:
			print("caffeine: stopped")
		return
	p = subprocess.Popen(argv, **detach_kwargs(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	_write_json(CAFFEINE, {"pid": p.pid, "until": want})
	if not quiet:
		print(f"caffeine: machine kept awake until {time.strftime('%H:%M', time.localtime(want))} (pid {p.pid})")


def caffeine_status():
	st = _read_json(CAFFEINE, {})
	if st.get("until", 0) > time.time():
		print(f"caffeine: on until {time.strftime('%H:%M', time.localtime(st['until']))} (pid {st.get('pid')})")
	else:
		print("caffeine: off")




def tooling_main(cmd, args):
	"""Dispatch for the v5 commands; True when handled."""
	args = list(args)
	if cmd in CAFFEINE_ACTIONS and os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			caffeine(60, quiet=True)
		except Exception:
			pass
	if cmd == "version":
		print(kit_version())
	elif cmd == "stats":	# stats [show|record|summary|brief|agent-tokens ...]; no args = record newest session + 3-line summary
		run_stats(args or ["brief"])
	elif cmd == "platform-check":	# self-test of the OS helpers; exit 0 = all OK
		sys.exit(platform_check())
	elif cmd == "caffeine":	# caffeine [MINUTES|stop|status]
		a = args[0] if args else "60"
		if a == "status":
			caffeine_status()
		else:
			caffeine(0 if a == "stop" else float(a))
	elif cmd == "after-demo":
		pid = _opt(args, "--pid")
		owner = _opt(args, "--from", "master")
		if not args or args[0].startswith("-"):	# 9.3.0 (kit gap 3): `after-demo --list` once queued "--list" as a command
			sys.exit('usage: master.py after-demo [--pid N] [--from NAME] "command"  (nothing queued; to see the queue: master.py after-demo-list)')
		after_demo_add(" ".join(args), int(pid) if pid else None, owner)
	elif cmd == "after-demo-watch":
		after_demo_watch()
	elif cmd == "after-demo-list":
		after_demo_list()
	elif cmd == "demo-open":	# exit 0 = a demo GAME process is open (not just a demo script); prints it
		m = busy_matches(games_only="--any" not in args)
		print(f"open: {m[0][1]}" if m else "none open")
		sys.exit(0 if m else 1)
	elif cmd == "after-demo-clear":
		after_demo_clear()
	elif cmd == "q-add":
		usage = ('usage: master.py q-add --title "short title" [--board B] [--where "x,y"] [--asked YYYY-MM-DD] [--default a|TEXT] [--supersedes N]\n'
		         '        [--task N] [--agent JOB] [--session NAME] [--model ID] [--source chat|demo|review|agent-report] [--category C] [--blocks N[,N]] [--batch ID] "question"\n'
		         '(--title is required; nothing was added)')
		try:
			kw = {k: _opt(args, "--" + k) for k in ("board", "where", "title", "asked", "default", "supersedes")}
			pv = {k: _opt(args, "--" + k) for k in ("task", "agent", "session", "model", "source", "category", "blocks", "batch")}	# 10.2.0
		except IndexError:
			sys.exit(usage)
		if not args or not kw.get("title") or args[0].startswith("-"):
			sys.exit(usage)
		if kw.get("supersedes"):
			try:
				kw["supersedes"] = int(str(kw["supersedes"]).lstrip("Qq"))
			except ValueError:
				sys.exit(usage)
		check_choice(pv["source"], _submod("ledger").Q_SOURCES, "--source")
		check_choice(pv["category"], _submod("ledger").Q_CATEGORIES, "--category")
		prov = {"task": parse_tasks(pv["task"])[0] if pv["task"] else None, "agent": pv["agent"], "session_name": pv["session"],
		        "model": pv["model"], "source": pv["source"], "category": pv["category"],
		        "blocks": parse_tasks(pv["blocks"]) if pv["blocks"] else None}
		q_add(" ".join(args), prov=prov, batch=pv["batch"], **{k: v for k, v in kw.items() if v})
	elif cmd == "q-list":
		q_list("--all" in args, "--full" in args)
	elif cmd == "q-asked" and args:
		reason = _opt(args, "--reason")	# 10.2.0
		if len(args) != 1:
			sys.exit('usage: master.py q-asked N [--reason "why asked again"]')
		q_asked(int(args[0]), reason)
	elif cmd == "q-answer" and len(args) >= 2:
		date = _opt(args, "--date")
		atype = check_choice(_opt(args, "--type"), _submod("ledger").ANSWER_TYPES, "--type")	# 10.2.0
		q_answer(int(args[0]), " ".join(args[1:]), date, atype)
	elif cmd in ("q-history", "t-history", "q-reopen", "t-reopen") and args and args[0].lstrip("QqTt").isdigit():
		k, act = cmd[0], cmd.split("-")[1]
		n = int(args.pop(0).lstrip("QqTt"))
		if act == "history":
			if args:
				sys.exit(f"usage: master.py {cmd} N")
			item_history(k, n)
		else:
			reason, note = _opt(args, "--reason"), _opt(args, "--note")	# 10.2.0
			if args:
				sys.exit(f"usage: master.py {cmd} N [--reason {'|'.join(_submod('ledger').REWORK_REASONS)}] [--note TEXT]")
			item_reopen(k, n, check_choice(reason, _submod("ledger").REWORK_REASONS, "--reason") if k == "t" else reason, note)
	elif cmd in ("t-show", "q-show") and len(args) == 1 and args[0].lstrip("QqTt").isdigit():	# T80
		_submod("ledger").item_show(cmd[0], int(args[0].lstrip("QqTt")))
	elif cmd in ("t-set", "t-redo", "t-spend", "t-wait", "t-link", "t-size", "t-check", "q-cost", "q-rule"):	# 10.2.0
		ledger_field_cmd(cmd, args)
	elif cmd == "report":	# 10.2.0
		report_cmd(args)
	elif cmd == "ledger-stats":
		ledger_stats()
	elif cmd == "ledger-import":
		ledger_import()
	elif cmd == "t-add":
		usage = 'usage: master.py t-add --title "short title" [--source S] [--added YYYY-MM-DD] [--category C] [--batch ID] "task"'
		literal = None
		if "--" in args:	# everything after a bare "--" is task text, even if it starts with "-"
			k = args.index("--")
			literal, args = args[k + 1:], args[:k]
		try:
			title, source, added = _opt(args, "--title"), _opt(args, "--source", "user"), _opt(args, "--added")
			category, batch = _opt(args, "--category"), _opt(args, "--batch")	# 10.2.0
		except IndexError:
			sys.exit(usage)
		if literal is not None:
			args = args + literal
			if not args or not title:
				sys.exit(usage)
		elif not args or not title or args[0].startswith("-"):
			sys.exit(usage)
		t_add(" ".join(args), title, source, added, check_choice(category, _submod("ledger").T_CATEGORIES, "--category"), batch)
	elif cmd == "t-list":
		t_list("--all" in args, "--full" in args)
	elif cmd == "t-status" and len(args) >= 2:
		t_status(int(args[0]), " ".join(args[1:]))
	elif cmd == "t-done" and len(args) >= 2:
		auto_size = "--auto-size" in args
		args = [a for a in args if a != "--auto-size"]
		date = _opt(args, "--date")
		outcome, sup, dup = _opt(args, "--outcome"), _opt(args, "--superseded-by"), _opt(args, "--duplicate-of")	# 10.2.0
		note_opt = _opt(args, "--note")
		rest = args[1:]
		if rest and rest[0].startswith("-"):
			sys.exit('usage: master.py t-done N "RESULT" [--note TEXT] [--date YYYY-MM-DD] [--outcome O] [--superseded-by M] [--duplicate-of M] [--auto-size]\n'
			         f'  unknown flag: {rest[0]}')
		result_text = " ".join(rest).strip()
		if note_opt:
			result_text = f"{result_text} — {note_opt}".strip(" —") if result_text else note_opt.strip()
		if not result_text:
			sys.exit('usage: master.py t-done N "RESULT" [--note TEXT] [--date YYYY-MM-DD] [--auto-size]\n  missing result text')
		t_done(int(args[0]), result_text, date, check_choice(outcome, _submod("ledger").T_OUTCOMES, "--outcome"),
		       parse_tasks(sup)[0] if sup else None, parse_tasks(dup)[0] if dup else None, auto_size=auto_size)
	elif cmd == "lock-files" and len(args) >= 2:
		sid = _opt(args, "--session")
		lock_files(args[0], args[1:], session_id=sid)
	elif cmd == "unlock-files" and len(args) >= 1:
		unlock_files(args[0], args[1:] or None)
	elif cmd == "file-locks":
		file_locks_list()
	elif cmd == "dashboard":
		dash = os.path.join(KIT_DIR, "dashboard.py")
		sys.exit(subprocess.run([sys.executable, "-I", dash] + args,
		                        env=dict(os.environ, SESSION_MASTER_PROJECT_DIR=PROJECT, CLAUDE_PROJECT_DIR=PROJECT,
		                                 SESSION_MASTER_DIR=STATE, CLAUDE_MASTER_DIR=STATE)).returncode)
	elif cmd == "t-tokens":	# 10.2.0: t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]
		usage = "usage: master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]"
		try:
			kw = {k: _opt(args, "--" + k) for k in ("model", "agent", "kind", "note", "seconds")}
		except IndexError:
			sys.stderr.write(usage + "\n  missing or wrong: a value after a --flag\n")
			sys.exit(2)
		if len(args) != 2 or args[0].startswith("-") or args[1].startswith("-"):
			sys.stderr.write(usage + "\n  missing or wrong: %s\n" % ("N and TOKENS" if len(args) < 2 else "extra arguments " + " ".join(args[2:])))
			sys.exit(2)
		task_tokens_add(parse_tasks(args[0]), parse_count(args[1]), agent=kw["agent"], model=kw["model"], agent_kind=kw["kind"], note=kw["note"],
		                seconds=parse_seconds(kw["seconds"]) if kw["seconds"] is not None else None)
	elif cmd == "keep-list":	# 9.6.0: jobs whose work files no cleanup may delete (open questions, not installed, waiting)
		keep_list("--names" in args)
	elif cmd == "close-status" and args == ["--list"]:	# 9.6.0: every status file without a STATUS line whose work looks over
		if not close_lines(show=10 ** 6):
			print("no status file to close")
	elif cmd == "close-status" and args[:1] == ["--auto"]:	# T80
		close_auto("--dry" in args)
	elif cmd == "close-status" and args[:1] == ["--all"]:	# 9.7.0: close every --list row quiet for >= --min-hours (default 24)
		rest = [a for a in args[1:]]
		mh = 24.0
		if "--min-hours" in rest:
			i = rest.index("--min-hours")
			mh = float(rest[i + 1])
			del rest[i:i + 2]
		dry = "--dry" in rest
		rest = [a for a in rest if a != "--dry"]
		if not rest or rest[0].startswith("-"):
			sys.exit('usage: master.py close-status --all "REASON" [--min-hours H] [--dry]')
		close_all(" ".join(rest), mh, dry)
	elif cmd == "close-status" and len(args) >= 2 and not args[0].startswith("-"):	# 9.6.0: append a dated line + STATUS: DONE
		close_status(args[0], " ".join(args[1:]))
	elif cmd == "q-note" and args:	# 9.6.0: demo turn-log text: options + what OK means, e.g. q-note 12,14
		q_note([int(x) for x in re.findall(r"\d+", " ".join(args))])
	elif cmd == "code-agents":	# 9.6.0: RUNNING agents whose status/brief names FILE... (or any source file)
		for a, k, n in code_agents(args):
			print("%s %s %s" % (a, k, ", ".join(n)))
	elif cmd == "status-all":
		status_all()
		plugin_print("status")
	elif cmd == "start-load":	# 9.7.0
		start_load()
	elif cmd == "handover-age":
		a = handover_age()
		if not a:
			print("no handover file")
		else:
			handover_stale_line(always=True)
	elif cmd == "archive" and args:
		before = _opt(args, "--orphaned-before")
		archive(tuple(args), before)
	elif cmd == "fence":
		print(current_fence_token())
	elif cmd == "archive-state":
		_submod("archiver").cli(args)
	elif cmd in ("agent-hook", "stop-hook"):	# hooks: fail open, always exit 0
		try:
			agent_hook() if cmd == "agent-hook" else stop_hook()
		except Exception:
			pass
		sys.exit(0)
	elif cmd == "brief" and args and not args[0].startswith("-"):
		job = args.pop(0)
		reg = "--no-register" not in args
		args = [a for a in args if a != "--no-register"]
		task = _opt(args, "--task")	# 10.2.0
		model = _opt(args, "--model", "mid")
		reason = _opt(args, "--model-reason") or _opt(args, "--fable-reason")
		brief(job, model, _opt(args, "--board"), _opt(args, "--from"), reg, _opt(args, "--continues"),
		      parse_tasks(task) if task else None, provider=_opt(args, "--provider"), reason=reason, repo=_opt(args, "--repo"))
	elif cmd == "brief-check" and len(args) == 1:
		brief_check(args[0])
	else:
		return False
	return True
# ==== end session tooling v5 ====

# ==== plugins (9.10.0) ====
# Project features beside an unmodified master.py: every <plugin folder>/*.py with a register(api) function (INSTRUCTIONS.md
# "Plugins"). Plugins are local project code with the same trust as master.py; the kit never downloads plugins. A plugin that fails to
# load is reported in one line (name + error) and skipped; an exception in a plugin callback is reported and never fails master.py.
PLUGIN_API_VERSION = "10.2.0"	# 10.1.0: on_prompt (UserPromptSubmit), on_post_tool (PostToolUse); 10.2.0: t_tokens event
PLUGIN_EVENTS = ("agent_add", "agent_done", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_status", "t_done", "handover_check",
                 # 10.1.0: kit actions
                 "master_claim", "inbox_post", "q_asked", "brief_written", "after_demo_queued", "after_demo_done",
                 # 10.2.0: task tokens, other ledger field events
                 "t_tokens", "ledger_event",
                 # 10.1.0: Claude Code hook events (stop-hook, session-hook, event-hook)
                 "stop", "session_start", "subagent_stop", "pre_compact", "notification", "session_end")
HOOK_EVENT_NAMES = {"Stop": "stop", "SessionStart": "session_start", "SubagentStop": "subagent_stop", "PreCompact": "pre_compact",
                    "Notification": "notification", "SessionEnd": "session_end"}	# Claude Code hook_event_name -> plugin event
PLUGIN_RESERVED = ("dirs", "files", "enabled", "disabled")	# keys of the "plugins" config object, never plugin names
BUILTIN_COMMANDS = frozenset((
	"claim", "status", "who", "am-i", "hook", "post", "inbox", "ack", "proc-add", "agent-add", "agent-done", "tokens", "procs",
	"proc-wait", "after-demo", "after-demo-watch", "after-demo-list", "after-demo-clear", "demo-open", "q-add", "q-list", "q-asked",
	"q-answer", "q-history", "t-history", "q-reopen", "t-reopen", "ledger-stats", "ledger-import", "t-add", "t-list", "t-status",
	"t-done", "brief", "brief-check", "keep-list", "close-status", "q-note", "code-agents", "status-all", "archive", "start-load",
	"handover-age", "agent-hook", "stop-hook", "version", "stats", "platform-check", "caffeine", "plugins", "plugin-api", "help", "install", "migrate",
	"prompt-hook", "post-hook", "session-hook", "event-hook",
	# 10.2.0
	"t-tokens", "t-set", "t-redo", "t-spend", "t-wait", "t-link", "t-size", "t-check", "q-cost", "q-rule", "report",
	# 10.5.0
	"lock-files", "unlock-files", "file-locks", "dashboard", "fence", "archive-state",
	# T80
	"t-show", "q-show"))
_PLUGIN_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_PLUGIN_EVENT_CUSTOM = re.compile(r"^plugin\.[A-Za-z][A-Za-z0-9_]*\.[a-z][a-z0-9_]*$")	# 10.1.0: api.emit / api.on custom events
_EMIT_DEPTH = [0]
_SQLITE_CONNS = {}	# 10.1.0: (plugin, path) -> sqlite3 connection of api.sqlite()


def _sqlite_close_all():
	for c in list(_SQLITE_CONNS.values()):
		try:
			c.close()
		except Exception:
			pass
	_SQLITE_CONNS.clear()
_PLUGIN_CMD = re.compile(r"^[a-z][a-z0-9-]*$")
_PLUGINS = None	# list of plugin records after load_plugins()
_PLUGIN_CMDS = {}	# command name -> {"func", "help", "args", "min_args", "rec"}
_PLUGINS_REPORTED = [False]


def _plugin_conf():
	c = CONFIG.get("plugins", {})
	return c if isinstance(c, dict) else {}


def plugin_dirs():
	"""Plugin folders: config "plugins": {"dirs": [...]} (relative to the project), default <folder of master.py>/plugins."""
	dirs = _plugin_conf().get("dirs") or [os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugins")]
	return [os.path.normpath(os.path.join(PROJECT, os.path.expanduser(d))) for d in dirs]


def _vtuple(v):
	n = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
	return tuple(n + [0] * (3 - len(n)))


def plugin_requires_ok(requires, have=PLUGIN_API_VERSION):
	"""`requires` = comma-separated clauses like ">=9.10" or ">=9.10, <10" (operators >= > <= < == !=; bare version = >=)."""
	ops = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
	       "==": lambda a, b: a == b, "!=": lambda a, b: a != b}
	for clause in str(requires).split(","):
		clause = clause.strip()
		if not clause:
			continue
		m = re.match(r"^(>=|<=|==|!=|>|<)?\s*(\d+(?:\.\d+){0,2})$", clause)
		if not m:
			raise ValueError("bad requires clause %r" % clause)
		if not ops[m.group(1) or ">="](_vtuple(have), _vtuple(m.group(2))):
			return False
	return True


def _oneline(ex):
	return ("%s: %s" % (type(ex).__name__, ex)).replace("\n", " ")[:300]


def _as_lines(r):
	if r is None:
		return []
	if isinstance(r, str):
		return [l for l in r.splitlines() if l.strip()]
	return [str(x) for x in r if x is not None and str(x).strip()]


class PluginAPI:
	"""The object passed to a plugin's register(api). Registrations take effect only when register() returns without an error."""

	def __init__(self, rec):
		self.name = rec["name"]
		self.version = PLUGIN_API_VERSION
		self.kit_version = kit_version()
		self.project_dir = PROJECT
		self.state_dir = STATE
		self.platform = PLATFORM
		self._rec = rec

	def command(self, name, func, help="", args="", min_args=0):
		"""New subcommand `master.py NAME ARGS...`: func(list_of_args) -> exit code (None = 0). Refused (warning, plugin still
		loads) when NAME is a built-in command, already taken by another plugin, or not lower-case letters/digits/'-'."""
		why = None
		if not isinstance(name, str) or not _PLUGIN_CMD.match(name):
			why = "not a valid command name (lower-case letters, digits, '-')"
		elif name in BUILTIN_COMMANDS:
			why = "a built-in master.py command has this name"
		elif name in _PLUGIN_CMDS:
			why = "already registered by plugin " + _PLUGIN_CMDS[name]["rec"]["name"]
		elif name in self._rec["pending_cmds"]:
			why = "registered twice by this plugin"
		elif not callable(func):
			why = "func is not callable"
		if why:
			self._rec["warnings"].append("command '%s' refused: %s" % (name, why))
			return False
		self._rec["pending_cmds"][name] = {"func": func, "help": str(help or ""), "args": str(args or ""), "min_args": int(min_args)}
		return True

	def _add(self, kind, func):
		if not callable(func):
			raise TypeError(kind + ": func is not callable")
		self._rec[kind].append(func)
		return func

	def on_claim(self, func):
		"""func() -> str or list of lines, printed by `claim` (prefixed [plugin])."""
		return self._add("claim", func)

	def on_status(self, func):
		"""func() -> str or list of lines, printed by `status` and `status-all` (prefixed [plugin])."""
		return self._add("status", func)

	def brief_pitfalls(self, func):
		"""func(job, model, board) -> str or list of lines, appended to the PITFALLS of `brief JOB`."""
		return self._add("pitfalls", func)

	def hook_check(self, func):
		"""func(tool_name, tool_input, data) -> None, ("deny", reason), ("allow", reason) or {"decision": ..., "reason": ...}.
		Runs in `master.py hook` (PreToolUse) before the built-in checks; any deny blocks the call (deny wins over allow)."""
		return self._add("hooks", func)

	def on_prompt(self, func):
		"""func(prompt, data) -> None, a string or a list of lines: text added to the session's context for this user prompt.
		Runs in `master.py prompt-hook` (UserPromptSubmit); the texts of all plugins are joined with newlines, plugins in name order."""
		return self._add("prompt", func)

	def on_stop(self, func):
		"""func(data) -> None, a string or a list of lines: a nudge when the session stops (10.8.0). A non-empty text makes the Stop hook
		block the stop once (reason = text), so the master continues with the next task. Runs in `master.py stop-hook`, never twice in a row."""
		return self._add("stop", func)

	def on_post_tool(self, func):
		"""func(tool_name, tool_input, data) after a tool call finished; return value ignored (observe only).
		Runs in `master.py post-hook` (PostToolUse) for the tools of that hook entry's matcher; data has "tool_response"."""
		return self._add("post", func)

	def on_session_start(self, func):
		"""func(source, data) -> None, a string or a list of lines: text added to the context of a starting session (source = startup,
		resume, clear or compact). Runs in `master.py session-hook` (SessionStart); texts joined like on_prompt."""
		return self._add("session", func)

	def on(self, event, func):
		"""func(payload) for a lifecycle event (PLUGIN_EVENTS); payload is a read-only mapping with "event" and "time"."""
		if event not in PLUGIN_EVENTS and not (isinstance(event, str) and _PLUGIN_EVENT_CUSTOM.match(event)):
			raise ValueError("unknown event %r (custom events: plugin.<plugin>.<event>; kit events: %s)" % (event, ", ".join(PLUGIN_EVENTS)))
		if not callable(func):
			raise TypeError("on(%s): func is not callable" % event)
		self._rec["events"].setdefault(event, []).append(func)
		return func

	def emit(self, event, payload=None, **fields):
		"""10.1.0: fire the custom event plugin.<this plugin>.<EVENT> (EVENT: lower-case letters, digits, '_') to every plugin that
		registered it with api.on(); payload = dict PAYLOAD + FIELDS (same rules as kit events: small fields, large data as *_path).
		Returns the number of callbacks called. Nested emits deeper than 5 are dropped."""
		if not isinstance(event, str) or not re.match(r"^[a-z][a-z0-9_]*$", event):
			raise ValueError("emit: event name must be lower-case letters, digits, '_'")
		if _EMIT_DEPTH[0] >= 5:
			return 0
		full = "plugin.%s.%s" % (self.name, event)
		data = dict(payload or {})
		data.update(fields)
		data = {k: v for k, v in data.items() if isinstance(k, str) and k not in ("event", "time")}
		n = sum(len(r["events"].get(full, [])) for r in _loaded_plugins())
		_EMIT_DEPTH[0] += 1
		try:
			plugin_event(full, **data)
		finally:
			_EMIT_DEPTH[0] -= 1
		return n

	def config(self, section=None):
		"""Copy of session-master.json "plugins": {SECTION: {...}} (default SECTION = this plugin's name); {} when missing."""
		v = _plugin_conf().get(section or self.name, {})
		return json.loads(json.dumps(v)) if isinstance(v, dict) else {}

	def state_path(self, name):
		"""Path of a file of this plugin under <state dir>/plugins/<plugin>/ (the folder is created)."""
		d = os.path.join(STATE, "plugins", self.name)
		os.makedirs(d, exist_ok=True)
		return os.path.join(d, os.path.basename(str(name)))

	def sqlite(self, name):
		"""10.1.0: sqlite3 connection to <state dir>/plugins/<plugin>/<basename of NAME> (this plugin's private DB), set up for several
		processes: journal_mode=WAL, busy_timeout 5000 ms, synchronous=NORMAL, autocommit (isolation_level=None; group writes with
		BEGIN IMMEDIATE ... COMMIT). One connection per plugin + name per process, closed at exit. Errors raise sqlite3.Error (caught
		like any callback error when not handled)."""
		import sqlite3
		path = self.state_path(name)
		key = (self.name, path)
		c = _SQLITE_CONNS.get(key)
		if c is not None:
			return c
		c = sqlite3.connect(path, timeout=5.0, isolation_level=None)
		try:
			c.execute("PRAGMA busy_timeout=5000")
			c.execute("PRAGMA journal_mode=WAL")
			c.execute("PRAGMA synchronous=NORMAL")
		except Exception:
			c.close()
			raise
		if not _SQLITE_CONNS:
			import atexit
			atexit.register(_sqlite_close_all)
		_SQLITE_CONNS[key] = c
		return c

	# ---- 10.1.0 actions: each runs the same code as the CLI command, its stdout goes to plugin.log (never to a hook's stdout);
	# any error or refusal (SystemExit, BLOCKED (master lock), exception) is logged and returns None / False. Plugins never start
	# Claude agents: api.post / api.ask ask the master instead.
	def _act(self, what, func, *a, **k):
		import contextlib
		import io
		buf_out, buf_err = io.StringIO(), io.StringIO()
		try:
			with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
				r = func(*a, **k)
		except (Exception, SystemExit) as ex:
			msg_ = str(ex.code) if isinstance(ex, SystemExit) else _oneline(ex)
			self.log(what, "FAILED:", msg_, buf_err.getvalue().strip())
			return None
		self.log(what, buf_out.getvalue().strip(), buf_err.getvalue().strip())
		return r

	def post(self, text):
		"""Post TEXT to the master inbox as `plugin:<name>` (= `master.py post --from plugin:<name> TEXT`); post number or None."""
		if not isinstance(text, str) or not text.strip():
			self.log("post FAILED: empty text")
			return None
		return self._act("post", post, "plugin:" + self.name, text)

	def ask(self, title, text, options=None, default=None):
		"""Numbered question (`q-add`, ledger when configured; master-only like the CLI): OPTIONS (list) are appended as
		"(a) ... (b) ...", DEFAULT is a letter or text. Q number or None (also when this session is not the master: BLOCKED)."""
		if not title or not text:
			self.log("ask FAILED: title and text are required")
			return None
		q = str(text).strip()
		if options:
			q += " " + " ".join("(%s) %s" % (chr(97 + i), o) for i, o in enumerate(list(options)[:26]))
		return self._act("ask", q_add, q, title=str(title), default=str(default) if default else None)

	def task(self, title, text):
		"""Numbered task (`t-add --source plugin:<name>`; master-only like the CLI). T number or None."""
		if not title or not text:
			self.log("task FAILED: title and text are required")
			return None
		return self._act("task", t_add, str(text), str(title), "plugin:" + self.name)

	def spawn(self, argv, what, log_path=None):
		"""Start ARGV (list, no shell) DETACHED and register it like `proc-add` (owner: the live master's name, else plugin:<name>),
		so procs / proc-wait / status-all see it. Output -> LOG_PATH (default state_path("spawn.log")). pid or None. Never for agents."""
		if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(x, str) for x in argv):
			self.log("spawn FAILED: argv must be a non-empty list of strings")
			return None
		log = os.path.abspath(log_path) if log_path else self.state_path("spawn.log")

		def go():
			pid = spawn_detached(list(argv), log)
			owner = (live_lock() or {}).get("name") or "plugin:" + self.name
			proc_add(owner, pid, "%s (plugin %s)" % (what, self.name), log=log, detached=True)
			return pid
		return self._act("spawn", go)

	def after_demo(self, cmd):
		"""Queue CMD like `master.py after-demo CMD` (same refusal: empty or starting with "-"). Queue number or None."""
		if not isinstance(cmd, str) or not cmd.strip() or cmd.lstrip().startswith("-"):
			self.log("after_demo FAILED: refused command %r" % (cmd,))
			return None
		owner = (live_lock() or {}).get("name") or "plugin:" + self.name
		return self._act("after_demo", after_demo_add, cmd, None, owner)

	def lock(self, name, timeout=10.0):
		"""Context manager: cross-process exclusive lock file <state dir>/plugins/<plugin>/<NAME>.lock (kit lock helpers, all OSes).
		Yields True when held, False after TIMEOUT seconds without it (the block still runs; check the value)."""
		import contextlib
		api = self

		@contextlib.contextmanager
		def cm():
			f, got = None, False
			try:
				f = open(api.state_path(os.path.basename(str(name)) + ".lock"), "a+")
				end = time.time() + max(0.0, float(timeout))
				while True:
					if lock_try(f):
						got = True
						break
					if time.time() >= end:
						api.log("lock", name, "timeout after", timeout)
						break
					time.sleep(0.05)
			except Exception as ex:
				api.log("lock", name, "FAILED:", _oneline(ex))
			try:
				yield got
			finally:
				if f is not None:
					try:
						if got:
							lock_un(f)
						f.close()
					except Exception:
						pass
		return cm()

	def run(self, args, timeout=10, cwd=None, env=None):
		"""Run a SHORT command: ARGS is a list (never a shell; a string is refused). The process (group) is killed after TIMEOUT
		seconds. Returns a dict {rc, stdout, stderr, timed_out, ok, error, stdout_path, stderr_path}: stdout/stderr are cut to 4096
		characters, the full text beyond the cap is saved under the plugin's state folder and named in *_path (else None). Logged to
		plugin.log and to the config "plugin_command_log" file (JSON lines). Never raises; errors give ok False."""
		res = {"rc": None, "stdout": "", "stderr": "", "timed_out": False, "ok": False, "error": None, "stdout_path": None,
		       "stderr_path": None}
		t0 = time.time()
		if not isinstance(args, (list, tuple)) or not args or not all(isinstance(x, str) for x in args):
			res["error"] = "args must be a non-empty list of strings (no shell)"
			self._run_log(args, cwd, res, t0)
			return res
		try:
			to = max(0.1, float(timeout))
			kw = {"creationflags": 0x00000200} if is_windows() else {"start_new_session": True}	# CREATE_NEW_PROCESS_GROUP
			e = None
			if env:
				e = dict(os.environ)
				e.update({str(k): str(v) for k, v in env.items()})
			p = subprocess.Popen(list(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
			                     cwd=cwd or PROJECT, env=e, **kw)
			try:
				out, err = p.communicate(timeout=to)
			except subprocess.TimeoutExpired:
				res["timed_out"] = True
				try:
					if is_windows():
						subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdout=subprocess.DEVNULL,
						               stderr=subprocess.DEVNULL, timeout=10)
					else:
						os.killpg(p.pid, signal.SIGKILL)
				except Exception:
					pass
				try:
					p.kill()
				except Exception:
					pass
				try:
					out, err = p.communicate(timeout=5)
				except Exception:
					out, err = b"", b""
			res["rc"] = p.returncode
			stamp = time.strftime("%Y%m%d-%H%M%S") + "-%d" % p.pid
			for k, data in (("stdout", out), ("stderr", err)):
				txt = (data or b"").decode("utf-8", "replace")
				if len(txt) > PAYLOAD_STR_MAX:
					path = self.state_path("run-%s.%s.txt" % (stamp, k))
					with open(path, "w", encoding="utf-8") as f:
						f.write(txt)
					res[k + "_path"] = path
					txt = txt[:PAYLOAD_STR_MAX] + "\n...[truncated %d chars; full output: %s_path]" % (len(txt) - PAYLOAD_STR_MAX, k)
				res[k] = txt
			res["ok"] = res["rc"] == 0 and not res["timed_out"]
			if res["timed_out"]:
				res["error"] = "timeout after %gs (process group killed)" % to
		except Exception as ex:
			res["error"] = _oneline(ex)
		self._run_log(args, cwd, res, t0)
		return res

	def _run_log(self, args, cwd, res, t0):
		cmd = " ".join(args) if isinstance(args, (list, tuple)) and all(isinstance(x, str) for x in args) else repr(args)
		self.log("run", cmd[:300], "rc=%s ok=%s timed_out=%s %s" % (res["rc"], res["ok"], res["timed_out"], res["error"] or ""))
		pat = CONFIG.get("plugin_command_log")
		if not pat or not isinstance(pat, str):
			return
		try:
			path = os.path.expanduser(pat.replace("YYYY-MM-DD", time.strftime("%Y-%m-%d")))
			if not os.path.isabs(path):
				path = os.path.join(PROJECT, path)
			os.makedirs(os.path.dirname(path), exist_ok=True)
			rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": "plugin:" + self.name, "cwd": os.path.abspath(cwd or PROJECT),
			       "command": cmd[:2000], "rc": res["rc"], "ok": res["ok"], "timed_out": res["timed_out"],
			       "seconds": round(time.time() - t0, 3), "error": res["error"]}
			with open(path, "a", encoding="utf-8") as f:
				f.write(json.dumps(rec, ensure_ascii=False) + "\n")
		except Exception:
			pass

	def notify(self, text, title=None):
		"""Desktop notification (macOS osascript, Linux notify-send, Windows PowerShell balloon); True when sent, False when no tool
		is there, MASTER_NO_NOTIFY=1 is set or it failed. Waits at most 5 s."""
		if os.environ.get("MASTER_NO_NOTIFY") == "1":
			return False
		title = str(title or "session-master: " + self.name)
		text = str(text)
		try:
			if PLATFORM == "darwin" and shutil.which("osascript"):
				q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
				argv = ["osascript", "-e", "display notification %s with title %s" % (q(text[:500]), q(title[:120]))]
			elif is_windows() and shutil.which("powershell"):
				q = lambda s: "'" + s.replace("'", "''") + "'"
				argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
				        "Add-Type -AssemblyName System.Windows.Forms; $n = New-Object System.Windows.Forms.NotifyIcon; "
				        "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; "
				        "$n.ShowBalloonTip(5000, %s, %s, 'Info'); Start-Sleep -Seconds 1; $n.Dispose()" % (q(title[:60]), q(text[:250]))]
			elif shutil.which("notify-send"):
				argv = ["notify-send", title[:120], text[:500]]
			else:
				return False
			subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
			return True
		except Exception as ex:
			self.log("notify FAILED:", _oneline(ex))
			return False

	def log(self, *parts):
		"""Append one timestamped line to <state dir>/plugins/<plugin>/plugin.log."""
		try:
			with open(self.state_path("plugin.log"), "a", encoding="utf-8") as f:
				f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(p) for p in parts).replace("\n", " ") + "\n")
		except Exception:
			pass


def _new_plugin_rec(name, path):
	return {"name": name, "path": path, "state": "?", "version": "?", "description": "", "error": None, "warnings": [],
	        "pending_cmds": {}, "commands": [], "claim": [], "status": [], "pitfalls": [], "hooks": [], "prompt": [], "post": [], "session": [], "stop": [],
	        "events": {}}


def _load_plugin(rec):
	import importlib.util
	modname = "session_master_plugin_" + rec["name"]
	old_bc = sys.dont_write_bytecode
	sys.dont_write_bytecode = True	# no __pycache__ in the project's plugin folder
	try:
		spec = importlib.util.spec_from_file_location(modname, rec["path"])
		mod = importlib.util.module_from_spec(spec)
		sys.modules[modname] = mod
		spec.loader.exec_module(mod)
		rec["version"] = str(getattr(mod, "version", None) or getattr(mod, "__version__", None) or "?")
		rec["description"] = ((getattr(mod, "__doc__", None) or "").strip().splitlines() or [""])[0][:120]
		req = getattr(mod, "requires", None)
		if req and not plugin_requires_ok(req):
			rec["state"], rec["error"] = "skipped", "requires %s, plugin API is %s" % (req, PLUGIN_API_VERSION)
			return
		reg = getattr(mod, "register", None)
		if not callable(reg):
			raise TypeError("no register(api) function")
		reg(PluginAPI(rec))
	except (Exception, SystemExit) as ex:
		sys.modules.pop(modname, None)
		rec["state"], rec["error"] = "failed", _oneline(ex)
		for k in ("claim", "status", "pitfalls", "hooks", "prompt", "post", "session", "stop"):
			rec[k] = []
		rec["events"], rec["pending_cmds"] = {}, {}
		return
	finally:
		sys.dont_write_bytecode = old_bc
	for name, c in rec["pending_cmds"].items():
		if name in _PLUGIN_CMDS:	# taken by a plugin loaded earlier: the first one (by name) keeps it
			rec["warnings"].append("command '%s' refused: already registered by plugin %s" % (name, _PLUGIN_CMDS[name]["rec"]["name"]))
			continue
		_PLUGIN_CMDS[name] = dict(c, rec=rec)
		rec["commands"].append(name)
	rec["pending_cmds"] = {}
	rec["state"] = "loaded"


def load_plugins(force=False):
	"""Load every plugin once per process, in name order. Config "plugins": {"dirs": [...], "files": [...], "enabled": [...],
	"disabled": [...], "<plugin>": {...}}; env MASTER_NO_PLUGINS=1 loads none."""
	global _PLUGINS
	if _PLUGINS is not None and not force:
		return _PLUGINS
	_PLUGINS = []
	_PLUGIN_CMDS.clear()
	if os.environ.get("MASTER_NO_PLUGINS") == "1":
		return _PLUGINS
	c = _plugin_conf()
	enabled = c.get("enabled")
	disabled = set(c.get("disabled") or [])
	paths = []
	for d in plugin_dirs():
		paths += sorted(glob.glob(os.path.join(d, "*.py")))
	paths += [os.path.normpath(os.path.join(PROJECT, os.path.expanduser(f))) for f in (c.get("files") or [])]
	found, dups = {}, []
	for p in paths:
		name = os.path.splitext(os.path.basename(p))[0]
		if name.startswith("_"):	# helper modules (_common.py, __init__.py) are not plugins
			continue
		if name in found:
			if os.path.normcase(found[name]) != os.path.normcase(p):
				dups.append((name, p))
			continue
		found[name] = p
	for name in sorted(found):
		rec = _new_plugin_rec(name, found[name])
		if name in PLUGIN_RESERVED or not _PLUGIN_NAME.match(name):
			rec["state"], rec["error"] = "failed", "invalid plugin name (letters, digits, '_'; not %s)" % "/".join(PLUGIN_RESERVED)
		elif name in disabled or (isinstance(enabled, list) and name not in enabled):
			rec["state"] = "disabled"
		elif not os.path.isfile(found[name]):
			rec["state"], rec["error"] = "failed", "file not found"
		else:
			_load_plugin(rec)
		_PLUGINS.append(rec)
	for name, p in dups:
		rec = _new_plugin_rec(name, p)
		rec["state"], rec["error"] = "failed", "duplicate plugin name (loaded from %s)" % found[name]
		_PLUGINS.append(rec)
	return _PLUGINS


def _loaded_plugins():
	try:
		return [r for r in load_plugins() if r["state"] == "loaded"]
	except Exception:
		return []


def _plugin_call(rec, what, func, *a):
	try:
		return func(*a)
	except (Exception, SystemExit) as ex:
		print("plugin %s: %s failed: %s" % (rec["name"], what, _oneline(ex)), file=sys.stderr)
		return None


def plugin_problems():
	"""One line per failed/skipped plugin and per refused registration."""
	out = []
	for r in load_plugins():
		if r["state"] in ("failed", "skipped"):
			out.append("plugin %s: %s: %s" % (r["name"], r["state"], r["error"]))
		out += ["plugin %s: %s" % (r["name"], w) for w in r["warnings"]]
	return out


def plugin_report():
	"""Print plugin_problems() to stderr once per process (every command except the hooks and `plugins`)."""
	if _PLUGINS_REPORTED[0]:
		return
	_PLUGINS_REPORTED[0] = True
	try:
		for l in plugin_problems():
			print(l, file=sys.stderr)
	except Exception:
		pass


def plugin_lines(kind, *a, prefix=True):
	"""Lines of every loaded plugin's KIND callbacks ("claim", "status", "pitfalls")."""
	out = []
	for rec in _loaded_plugins():
		for f in rec[kind]:
			for l in _as_lines(_plugin_call(rec, "on_" + kind if kind != "pitfalls" else "brief_pitfalls", f, *a)):
				out.append(("[%s] " % rec["name"] if prefix else "") + l)
	return out


def plugin_print(kind):
	for l in plugin_lines(kind):
		print(l)


PAYLOAD_STR_MAX = 4096	# 10.1.0: longer string fields are cut (marker added); large data travels as a *_path field


def _payload_fields(payload):
	"""10.1.0: payload rules: str fields > PAYLOAD_STR_MAX chars are cut with a marker; every `*_path` field (a file path) is made
	absolute and gets `*_size` (bytes) when the file exists and no size was given."""
	out = dict(payload)
	for k, v in list(out.items()):
		if isinstance(v, str) and len(v) > PAYLOAD_STR_MAX:
			out[k] = v[:PAYLOAD_STR_MAX] + "\n...[truncated %d chars; full data: the *_path field(s) of this event]" % (len(v) - PAYLOAD_STR_MAX)
		if k.endswith("_path") and isinstance(v, str) and v:
			p = os.path.expanduser(v)
			if not os.path.isabs(p):
				p = os.path.join(REPO, p)
			out[k] = os.path.normpath(p)
			sk = k[:-5] + "_size"
			if sk not in payload:
				try:
					out[sk] = os.path.getsize(out[k])
				except OSError:
					out[sk] = None
	return out


def plugin_event(event, **payload):
	"""Call every plugin's callbacks for EVENT with a read-only payload; never raises."""
	try:
		import types
		recs = [r for r in _loaded_plugins() if r["events"].get(event)]
		if not recs:
			return
		data = types.MappingProxyType(dict(_payload_fields(payload), event=event, time=time.strftime("%Y-%m-%d %H:%M:%S")))
		for rec in recs:
			for f in rec["events"][event]:
				_plugin_call(rec, "event " + event, f, data)
	except Exception:
		pass


def _plugin_decision(r):
	if r is None:
		return None
	if isinstance(r, str):
		r = (r, "")
	if isinstance(r, dict):
		r = (r.get("decision"), r.get("reason", ""))
	if isinstance(r, (tuple, list)) and r and str(r[0]).lower() in ("deny", "allow"):
		return str(r[0]).lower(), (str(r[1]) if len(r) > 1 and r[1] else "")
	return None


def plugin_hook_checks(data):
	"""(deny reasons, allow reasons) of every loaded plugin's hook_check for one PreToolUse call."""
	import types
	deny, allow = [], []
	recs = [r for r in _loaded_plugins() if r["hooks"]]
	if not recs:
		return deny, allow
	tool = data.get("tool_name", "")
	inp = types.MappingProxyType(dict(data.get("tool_input", {}) or {}))
	ro = types.MappingProxyType(dict(data))
	for rec in recs:
		for f in rec["hooks"]:
			d = _plugin_decision(_plugin_call(rec, "hook_check", f, tool, inp, ro))
			if d:
				(deny if d[0] == "deny" else allow).append("%s: %s" % (rec["name"], d[1] or d[0]))
	return deny, allow


def _prompt_text(r):
	"""on_prompt return value -> text ("" for nothing): a string as is (trailing newlines removed), a list joined with newlines."""
	if r is None:
		return ""
	if isinstance(r, str):
		return r.rstrip("\r\n") if r.strip() else ""
	if isinstance(r, (list, tuple)):
		return "\n".join(_as_lines(r))
	return ""


def _read_hook_json():
	"""The hook's JSON object from stdin, or None (bad JSON, not an object)."""
	try:
		data = json.load(sys.stdin)
	except Exception:
		return None
	return data if isinstance(data, dict) else None


def plugin_hook_event(event, data):
	"""10.1.0: fire plugin event EVENT with the hook JSON fields as payload ("event"/"time" are set by plugin_event)."""
	plugin_event(event, **{k: v for k, v in data.items() if isinstance(k, str) and k not in ("event", "time")})


def agents_stalled(minutes=None):
	"""T80 watchdog: [(agent, why, key)] for RUNNING agents with no status file (or no new status line) for MINUTES (default
	TOOLING["watchdog_minutes"] or 5) since they were registered / last wrote. key changes when the status file changes."""
	minutes = float(minutes if minutes is not None else TOOLING.get("watchdog_minutes", 5))
	now = time.time()
	out = []
	for e in read_procs():
		if e.get("kind") != "agent" or e.get("archived") or agent_state(e) != "RUNNING":
			continue
		try:
			since = time.mktime(time.strptime(e.get("added", ""), "%Y-%m-%d %H:%M:%S"))
		except Exception:
			continue
		sp = status_abspath(e.get("status"))
		if sp and os.path.exists(sp):
			mt = os.path.getmtime(sp)
			if now - mt >= minutes * 60:
				out.append((e["agent"], "status file has no new line for %d min" % ((now - mt) // 60), "%s@%d" % (e["agent"], mt)))
		elif now - since >= minutes * 60:
			out.append((e["agent"], "no status file %d min after start" % ((now - since) // 60), "%s@none" % e["agent"]))
	return out


def watchdog_lines(minutes=None, mark=True):
	"""T80: one line per stalled agent, each only ONCE per state (STATE/watchdog.json); for the master's prompt hook / task-loop push."""
	path = os.path.join(STATE, "watchdog.json")
	try:
		seen = json.load(open(path))
	except Exception:
		seen = {}
	lines, fresh = [], {}
	for agent, why, key in agents_stalled(minutes):
		if key in seen:
			continue
		fresh[key] = time.time()
		lines.append("WATCHDOG: agent %s: %s -> check it (master.py status-all)" % (agent, why))
	if fresh and mark:
		seen.update(fresh)
		try:
			os.makedirs(STATE, exist_ok=True)
			json.dump(dict(sorted(seen.items(), key=lambda kv: kv[1])[-200:]), open(path, "w"))
		except Exception:
			pass
	return lines


def _context_hook(kind, hook_event, first_arg, data, protocol="claude"):
	"""Run every loaded plugin's KIND callbacks (func(FIRST_ARG, data)); emit joined texts in PROTOCOL's native format."""
	import types
	recs = [r for r in _loaded_plugins() if r[kind]]
	texts = []
	if kind == "prompt":	# T80: stalled-agent watchdog, only for the verified master session
		try:
			if not master_blocks(session_pid()):
				texts.extend(watchdog_lines())
		except Exception:
			pass
	if not recs:
		P.emit_context_injection(protocol, hook_event, "\n".join(texts) if texts else None)
		return
	ro = types.MappingProxyType(dict(data))
	for rec in recs:
		for f in rec[kind]:
			t = _prompt_text(_plugin_call(rec, "on_" + {"prompt": "prompt", "session": "session_start"}[kind], f, first_arg, ro))
			if t:
				texts.append(t)
	P.emit_context_injection(protocol, hook_event, "\n".join(texts) if texts else None)


def prompt_hook():
	"""10.1.0 / 10.4.0: UserPromptSubmit / PreInvocation hook. Runs plugin on_prompt callbacks and emits native context."""
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	if proto == "antigravity" and int(raw.get("invocationNum") or 0) != 0:
		P.emit_context_injection(proto, "PreInvocation", None)
		return 0
	_context_hook("prompt", data.get("hook_event_name") or "UserPromptSubmit", data.get("prompt") if isinstance(data.get("prompt"), str) else "", data, protocol=proto)
	return 0


def session_hook():
	"""10.1.0 / 10.4.0: SessionStart hook. Fires session_start plugin event + on_session_start callbacks."""
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	plugin_hook_event("session_start", data)
	_context_hook("session", "SessionStart", data.get("source") if isinstance(data.get("source"), str) else "", data, protocol=proto)
	return 0


def event_hook():
	"""10.1.0 / 10.4.0: observe-only hook for lifecycle events in HOOK_EVENT_NAMES."""
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	ev = HOOK_EVENT_NAMES.get(str(data.get("hook_event_name", "")))
	if ev:
		plugin_hook_event(ev, data)
	P.emit_post_tool_noop(proto)
	return 0


def _tool_output_bytes(data, raw):
	"""Estimate byte size of a PostToolUse tool response across Claude and Antigravity payloads."""
	for src in (data, raw):
		if not isinstance(src, dict):
			continue
		for k in ("tool_response", "toolResponse", "tool_result", "toolResult", "response", "output", "result"):
			v = src.get(k)
			if v is None:
				continue
			if isinstance(v, str):
				return len(v.encode("utf-8", "replace"))
			try:
				return len(json.dumps(v).encode("utf-8", "replace"))
			except Exception:
				return len(str(v))
	return 0


def _maybe_auto_reindex(tool, tool_input):
	"""Opt-in debounced background re-index of doc-search.py / code-search.py after Edit/Write."""
	ar = CONFIG.get("auto_reindex")
	if not ar or (isinstance(ar, dict) and ar.get("enabled") is False):
		return
	if tool not in ("Edit", "Write"):
		return
	fp = (tool_input or {}).get("file_path") or (tool_input or {}).get("Path") or ""
	if not fp:
		return
	cooldown = int(ar.get("cooldown_seconds", 30)) if isinstance(ar, dict) else 30
	is_doc = fp.lower().endswith((".md", ".txt", ".rst", ".adoc"))
	script = os.path.join(KIT_DIR, "doc-search.py" if is_doc else "code-search.py")
	if not os.path.isfile(script):
		return
	stamp_path = os.path.join(STATE, "auto-reindex.json")
	st = _read_json(stamp_path, {})
	key = "doc" if is_doc else "code"
	now = time.time()
	if now - float(st.get(key) or 0) < cooldown:
		return
	st[key] = now
	_write_json(stamp_path, st)
	try:
		subprocess.Popen([sys.executable, "-I", script, "index"], cwd=PROJECT,
		                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
		                 start_new_session=not is_windows())
	except Exception:
		pass


def post_hook():
	"""10.1.0 / 10.4.0: PostToolUse hook. Runs plugin on_post_tool callbacks + optional large-output nudge & auto-reindex."""
	import types
	raw = _read_hook_json()
	if raw is None:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	tool = data.get("tool_name", "")
	ti = data.get("tool_input", {})
	recs = [r for r in _loaded_plugins() if r["post"]]
	if recs:
		inp = types.MappingProxyType(dict(ti) if isinstance(ti, dict) else {})
		ro = types.MappingProxyType(dict(data))
		for rec in recs:
			for f in rec["post"]:
				_plugin_call(rec, "on_post_tool", f, tool, inp, ro)

	_maybe_auto_reindex(tool, ti)

	# Large-output token nudge (enabled by default; disable via "large_output_guard": {"enabled": false})
	lg = CONFIG.get("large_output_guard")
	lg_enabled = (lg.get("enabled", True) is not False) if isinstance(lg, dict) else (lg is not False)
	lg_bytes = int(lg.get("threshold_bytes", 16384)) if isinstance(lg, dict) else 16384
	nudge = None
	if lg_enabled and tool in ("Bash", "Read") and lg_bytes > 0:
		out_sz = _tool_output_bytes(data, raw)
		if out_sz >= lg_bytes:
			kb = out_sz / 1024.0
			if tool == "Bash":
				nudge = f"LARGE OUTPUT ({kb:.0f} KB from Bash): consider a `--compact` wrapper script or piping through head/grep to save context tokens."
			else:
				nudge = f"LARGE OUTPUT ({kb:.0f} KB from Read): consider `code-search.py` / `doc-search.py` or narrower line ranges to save context tokens."
	if nudge:
		if proto == "antigravity":
			P.queue_antigravity_nudge(STATE, data.get("session_id") or "default", nudge)
			print("{}")
		else:
			P.emit_context_injection(proto, data.get("hook_event_name") or "PostToolUse", nudge)
	else:
		P.emit_post_tool_noop(proto)
	return 0


def plugin_command(cmd, args):
	"""Run a plugin command; False when CMD is not one."""
	if cmd in BUILTIN_COMMANDS:
		return False
	load_plugins()
	c = _PLUGIN_CMDS.get(cmd)
	if not c:
		return False
	if len(args) < c["min_args"]:
		sys.stderr.write("usage: master.py %s %s\n  missing arguments (plugin %s)\n" % (cmd, c["args"], c["rec"]["name"]))
		sys.exit(2)
	try:
		rc = c["func"](list(args))
	except SystemExit:
		raise
	except Exception as ex:
		print("plugin %s: command %s failed: %s" % (c["rec"]["name"], cmd, _oneline(ex)), file=sys.stderr)
		sys.exit(1)
	if isinstance(rc, int) and not isinstance(rc, bool) and rc:
		sys.exit(rc)
	return True


def plugins_cmd(check=False):
	"""`plugins [--check]`: one line per plugin (state, version, what it registered). --check: exit 1 when a plugin failed, was
	skipped or had a registration refused (loads and registers the plugins, runs none of their commands or callbacks)."""
	recs = load_plugins()
	dirs = plugin_dirs()
	rp = os.path.realpath(PROJECT)
	print("plugin API %s; folders: %s" % (PLUGIN_API_VERSION, ", ".join(
		"%s%s" % (os.path.relpath(os.path.realpath(d), rp).replace("\\", "/") if _under(os.path.realpath(d), rp) else d,
		          "" if os.path.isdir(d) else " (missing)") for d in dirs)))
	if os.environ.get("MASTER_NO_PLUGINS") == "1":
		print("MASTER_NO_PLUGINS=1: no plugin loaded")
	if not recs:
		print("no plugins")
	bad = 0
	for r in recs:
		if r["state"] == "loaded":
			ev = sorted(r["events"])
			parts = ["commands: " + (", ".join(r["commands"]) or "-")]
			for k, label in (("claim", "claim"), ("status", "status"), ("pitfalls", "brief"), ("hooks", "hook"), ("prompt", "prompt"),
			                 ("post", "post-tool"), ("session", "session-start"), ("stop", "stop")):
				if r[k]:
					parts.append("%s: %d" % (label, len(r[k])))
			if ev:
				parts.append("events: " + ", ".join(ev))
			print("LOADED   %s %s | %s%s" % (r["name"], r["version"], "; ".join(parts), (" | " + r["description"]) if r["description"] else ""))
		elif r["state"] == "disabled":
			print("DISABLED %s (config plugins.disabled / plugins.enabled)" % r["name"])
		else:
			bad += 1
			print("%s %s %s | %s" % (r["state"].upper().ljust(8), r["name"], r["version"], r["error"]))
		for w in r["warnings"]:
			bad += 1
			print("WARNING  %s: %s" % (r["name"], w))
	if check:
		print("plugins --check: %s" % ("OK" if not bad else "%d problem(s)" % bad))
		return 1 if bad else 0
	return 0


def usage_text():
	"""Module help plus the commands of the loaded plugins."""
	try:
		load_plugins()
	except Exception:
		pass
	rows = ["python3 -I session-master-kit/master.py %s%s   # %s (plugin %s)" % (n, (" " + c["args"]) if c["args"] else "", c["help"] or "-",
	        c["rec"]["name"]) for n, c in sorted(_PLUGIN_CMDS.items())]
	return __doc__ + (("\nPlugin commands:\n" + "\n".join(rows) + "\n") if rows else "")
# ==== end plugins ====


# ==== short usage errors (9.8.0) ====
def _has_int(v):
	try:
		int(v)
		return True
	except (TypeError, ValueError):
		return False


def _default_sender():
	"""T80: name of the live, verified master when THIS process is it (else None: `post` keeps requiring --from)."""
	try:
		lock = read_lock()
		if lock and lock.get("name") and owner_state(lock) == "alive" and lock.get("pid") == session_pid() and not _owner_mismatch(lock, session_pid()):
			return lock["name"]
	except Exception:
		pass
	return None


def _usage_missing(cmd, a):
	"""(usage line, what is missing) when the arguments of a subcommand are incomplete or wrong, else None."""
	if cmd == "claim":
		return ("claim NAME", "NAME") if len(a) != 1 else None
	if cmd == "post":
		u = 'post --from NAME "TEXT"'
		if a[:1] != ["--from"]:
			return (u, "--from NAME")
		if len(a) < 2:
			return (u, "NAME")
		return (u, "TEXT") if len(a) < 3 else None
	if cmd == "proc-add":
		u = 'proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]'
		for i, w in enumerate(("--from", "NAME", "PID", "WHAT IT DOES")):
			if len(a) <= i or (i == 0 and a[0] != "--from"):
				return (u, w)
		return (u, "PID must be a number, got " + a[2]) if not _has_int(a[2]) else None
	if cmd == "agent-add":
		u = 'agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]]'
		if a[:1] != ["--from"]:
			return (u, "--from NAME")
		for i, w in ((1, "NAME"), (2, "AGENT"), (3, "WHAT IT DOES")):
			if len(a) <= i:
				return (u, w)
		if len(a) < 5 or a[4] != "--status":
			return (u, "--status FILE")
		if len(a) < 6:
			return (u, "FILE after --status")
		if len(a) == 6:
			return None
		if a[6] == "--task":	# 10.2.0
			return (u, "N[,N] after --task") if len(a) == 7 else (None if len(a) == 8 else (u, "too many arguments (quote the text)"))
		return (u, "too many arguments (quote the text)")
	if cmd == "agent-done":
		return ("agent-done AGENT [--tokens N] [--model M] [--kind K] [--task N[,N]] [--seconds S | --duration-ms MS]", "AGENT") if not a else None
	if cmd == "ack":
		return ("ack N", "N (a number)") if len(a) != 1 or not _has_int(a[0]) else None
	if cmd in ("q-asked", "q-answer", "t-status", "t-done"):
		u = {"q-asked": "q-asked N", "q-answer": 'q-answer N "ANSWER" [--date YYYY-MM-DD]', "t-status": 't-status N "STATUS TEXT"',
		     "t-done": 't-done N "RESULT" [--date YYYY-MM-DD]'}[cmd]
		if not a or not _has_int(a[0]):
			return (u, "N (a number)")
		return (u, "the text") if cmd != "q-asked" and len(a) < 2 else None
	if cmd in ("brief", "brief-check"):
		return (cmd + " JOB" + (" [--provider P] [--model M] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2] [--task N[,N]]" if cmd == "brief" else ""), "JOB") \
			if not a or a[0].startswith("-") else None
	if cmd == "archive":
		return ("archive JOB [JOB ...] | archive --orphaned-before DATE", "JOB") if not a else None
	return None


def usage_gate(cmd, args):
	"""Wrong or missing arguments: ONE usage line plus what is missing, exit 2 (not the whole module help)."""
	m = _usage_missing(cmd, list(args))
	if m:
		sys.stderr.write("usage: master.py %s\n  missing or wrong: %s (full help: master.py --help)\n" % m)
		sys.exit(2)
# ==== end short usage errors ====


def unknown_command_text(cmd):
	"""T80: one compact line (+ did-you-mean) instead of the whole help dump for an unknown command or wrong arguments."""
	import difflib
	try:
		load_plugins()
	except Exception:
		pass
	known = sorted(set(BUILTIN_COMMANDS) | set(_PLUGIN_CMDS) | {"help"})
	if cmd in known:
		return "master.py %s: missing or wrong arguments. Try: master.py help %s   (all commands: master.py --help)" % (cmd, cmd)
	close = difflib.get_close_matches(cmd, known, n=3, cutoff=0.6)
	return "master.py: unknown command '%s'.%s All commands: master.py --help" % (cmd, (" Did you mean: " + ", ".join(close) + "?") if close else "")


def help_command(topic=None):
	"""Print focused usage for TOPIC (one subcommand) without dumping full help or forcing agents to read master.py."""
	if not topic:
		print(usage_text())
		return 0
	t = topic.strip().lstrip("-")
	full = usage_text().splitlines()
	hits = []
	capture = False
	for line in full:
		if "master.py " in line and re.search(r"(?:master\.py\s+|\|\s+)" + re.escape(t) + r"(?:\b|\s|$)", line):
			hits.append(line)
			capture = True
		elif capture and (line.startswith(" " * 20) or line.startswith("\t")):
			hits.append(line)
		else:
			capture = False
	load_plugins()
	if t in _PLUGIN_CMDS:
		c = _PLUGIN_CMDS[t]
		hits.append(f"python3 -I {KIT_REL}/master.py {t} {c['args']}   # {c['help']} (plugin {c['rec']['name']})")
	if not hits:
		print(f"no help entry for '{topic}'. Run `python3 -I {KIT_REL}/master.py --help` or `plugin-api`.")
		return 1
	print("\n".join(hits))
	return 0


def plugin_api_cheatsheet():
	"""Print a concise plugin API reference so agents never need to open the 245 KB master.py file."""
	print(f"""session-master-kit Plugin API {PLUGIN_API_VERSION} (place *.py with `def register(api):` in {KIT_REL}/plugins/)

Registration methods on `api`:
  api.command(name, func, help="", args="", min_args=0)     # CLI subcommand: func(args_list) -> int|None
  api.on(event, func)                                       # lifecycle callback: func(payload_ro)
  api.emit(event, payload=None, **fields)                   # fire custom event plugin.<name>.<event>
  api.hook_check(func)                                      # PreToolUse: func(tool, tool_input, data) -> ("deny"|"allow", reason) | None
  api.on_prompt(func)                                       # UserPromptSubmit: func(prompt, data) -> str | None
  api.on_post_tool(func)                                    # PostToolUse (observe): func(tool, tool_input, data)
  api.on_claim(func) / api.on_status(func)                  # 1-line summary printed on claim / status / status-all
  api.brief_pitfalls(func)                                  # func(job, model, board) -> str | list[str] added to brief
  api.config(default=None)                                  # plugin config block from session-master.json -> plugins.<name>
  api.state_dir() / api.sqlite(filename="state.db")         # isolated state folder / sqlite3 connection
  api.project_dir / api.kit_dir / api.state_root            # paths

Kit events (PLUGIN_EVENTS):
  {", ".join(PLUGIN_EVENTS)}

CLI inspection:
  python3 -I {KIT_REL}/master.py plugins [--check]
  python3 -I {KIT_REL}/master.py help <subcommand>""")
	return 0



# ==== lazy-loaded submodules (reporting.py, ledger.py, installer.py) ====
_SUBMODS = {}
_SUBMOD_EXPORTS = {
	'METRIC_NOTE': 'reporting',
	'REPORT_SECTIONS': 'reporting',
	'REPORT_TITLES': 'reporting',
	'_STATS_MOD': 'reporting',
	'_classify': 'reporting',
	'_fmt_val': 'reporting',
	'_jsonl': 'reporting',
	'_trend': 'reporting',
	'_utc_epoch': 'reporting',
	'report': 'reporting',
	'report_cmd': 'reporting',
	'report_data': 'reporting',
	'tokens_report': 'reporting',
	'ANSWER_TYPES': 'ledger',
	'BATCH_SECONDS': 'ledger',
	'KIND_ALIASES': 'ledger',
	'LEDGER_FIELD_CMDS': 'ledger',
	'Q_CATEGORIES': 'ledger',
	'Q_HEAD': 'ledger',
	'Q_PROV_FIELDS': 'ledger',
	'Q_SOURCES': 'ledger',
	'REWORK_REASONS': 'ledger',
	'T_CATEGORIES': 'ledger',
	'T_HEAD': 'ledger',
	'T_OUTCOMES': 'ledger',
	'WAIT_REASONS': 'ledger',
	'_INT': 'ledger',
	'_LEDGER_WARNED': 'ledger',
	'_QIDS': 'ledger',
	'_USD': 'ledger',
	'_YN': 'ledger',
	'_bad_value': 'ledger',
	'_epoch': 'ledger',
	'_field_date': 'ledger',
	'_git_diff_numstat': 'ledger',
	'_insert_after_status': 'ledger',
	'_legacy_q_load': 'ledger',
	'_legacy_t_load': 'ledger',
	'_num': 'ledger',
	'_q_block': 'ledger',
	'_qt_paths': 'ledger',
	'_raw_open_form': 'ledger',
	'_sha_file': 'ledger',
	'_t_block': 'ledger',
	'_view_head': 'ledger',
	'_views_file': 'ledger',
	'answer_type': 'ledger',
	'check_choice': 'ledger',
	'fmt_dur': 'ledger',
	'fmt_tokens': 'ledger',
	'item_event': 'ledger',
	'item_history': 'ledger',
	'item_reopen': 'ledger',
	'kind_category': 'ledger',
	'ledger_append': 'ledger',
	'ledger_events': 'ledger',
	'ledger_field_cmd': 'ledger',
	'ledger_hint': 'ledger',
	'ledger_import': 'ledger',
	'ledger_mode': 'ledger',
	'ledger_path': 'ledger',
	'ledger_replay': 'ledger',
	'ledger_stats': 'ledger',
	'master_only_write': 'ledger',
	'parse_count': 'ledger',
	'parse_seconds': 'ledger',
	'parse_tasks': 'ledger',
	'q_add': 'ledger',
	'q_answer': 'ledger',
	'q_asked': 'ledger',
	'q_asked_dates': 'ledger',
	'q_created_text': 'ledger',
	'q_facts': 'ledger',
	'q_facts_text': 'ledger',
	'q_field': 'ledger',
	'q_find': 'ledger',
	'q_list': 'ledger',
	'q_load': 'ledger',
	'q_num': 'ledger',
	'q_path': 'ledger',
	'q_provenance': 'ledger',
	'q_save': 'ledger',
	'q_title': 'ledger',
	'q_unlabelled_default': 'ledger',
	'resolve_model_id': 'ledger',
	'span_text': 'ledger',
	't_add': 'ledger',
	't_done': 'ledger',
	't_find': 'ledger',
	't_list': 'ledger',
	't_load': 'ledger',
	't_num': 'ledger',
	't_path': 'ledger',
	't_save': 'ledger',
	't_status': 'ledger',
	'task_facts': 'ledger',
	'task_facts_text': 'ledger',
	'task_spans': 'ledger',
	'task_token_lines': 'ledger',
	'task_token_rows': 'ledger',
	'task_token_summary': 'ledger',
	'merge_intervals': 'ledger',
	'active_seconds': 'ledger',
	'task_tokens_add': 'ledger',
	'task_wait_seconds': 'ledger',
	'tokens_note': 'ledger',
	'ts_now': 'ledger',
	'view_check': 'ledger',
	'write_view': 'ledger',
	'FORWARDER_MARK': 'installer',
	'_NOT_PAYLOAD': 'installer',
	'_PROJECT_OWNED': 'installer',
	'_atomic_write': 'installer',
	'_read_text': 'installer',
	'_same_file': 'installer',
	'_settings_files': 'installer',
	'forwarder_text': 'installer',
	'install_kit': 'installer',
	'is_forwarder': 'installer',
	'kit_payload': 'installer',
	'migrate': 'installer',
	'platform_check': 'installer',
}


class _SelfProxy:
	def __getattr__(self, name):
		g = globals()
		if name in g:
			return g[name]
		return __getattr__(name)

	def __setattr__(self, name, value):
		globals()[name] = value


_SELF_PROXY = _SelfProxy()


def _submod(name):
	mod = _SUBMODS.get(name)
	if mod is None:
		import importlib.util
		_prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = importlib.util.spec_from_file_location("session_master_" + name, os.path.join(KIT_DIR, name + ".py"))
			mod = importlib.util.module_from_spec(spec)
			mod.M = sys.modules.get(__name__) or _SELF_PROXY
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = _prev
		_SUBMODS[name] = mod
	return mod


def __getattr__(name):
	mod_name = _SUBMOD_EXPORTS.get(name)
	if mod_name is not None:
		return getattr(_submod(mod_name), name)
	raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

def _epoch(*a, **kw): return _submod('ledger')._epoch(*a, **kw)
def check_choice(*a, **kw): return _submod('ledger').check_choice(*a, **kw)
def install_kit(*a, **kw): return _submod('installer').install_kit(*a, **kw)
def item_event(*a, **kw): return _submod('ledger').item_event(*a, **kw)
def item_history(*a, **kw): return _submod('ledger').item_history(*a, **kw)
def item_reopen(*a, **kw): return _submod('ledger').item_reopen(*a, **kw)
def ledger_append(*a, **kw): return _submod('ledger').ledger_append(*a, **kw)
def ledger_field_cmd(*a, **kw): return _submod('ledger').ledger_field_cmd(*a, **kw)
def ledger_hint(*a, **kw): return _submod('ledger').ledger_hint(*a, **kw)
def ledger_import(*a, **kw): return _submod('ledger').ledger_import(*a, **kw)
def ledger_mode(*a, **kw): return _submod('ledger').ledger_mode(*a, **kw)
def ledger_stats(*a, **kw): return _submod('ledger').ledger_stats(*a, **kw)
def migrate(*a, **kw): return _submod('installer').migrate(*a, **kw)
def parse_count(*a, **kw): return _submod('ledger').parse_count(*a, **kw)
def parse_seconds(*a, **kw): return _submod('ledger').parse_seconds(*a, **kw)
def parse_tasks(*a, **kw): return _submod('ledger').parse_tasks(*a, **kw)
def platform_check(*a, **kw): return _submod('installer').platform_check(*a, **kw)
def q_add(*a, **kw): return _submod('ledger').q_add(*a, **kw)
def q_answer(*a, **kw): return _submod('ledger').q_answer(*a, **kw)
def q_asked(*a, **kw): return _submod('ledger').q_asked(*a, **kw)
def q_field(*a, **kw): return _submod('ledger').q_field(*a, **kw)
def q_list(*a, **kw): return _submod('ledger').q_list(*a, **kw)
def q_load(*a, **kw): return _submod('ledger').q_load(*a, **kw)
def q_num(*a, **kw): return _submod('ledger').q_num(*a, **kw)
def report_cmd(*a, **kw): return _submod('reporting').report_cmd(*a, **kw)
def resolve_model_id(*a, **kw): return _submod('ledger').resolve_model_id(*a, **kw)
def t_add(*a, **kw): return _submod('ledger').t_add(*a, **kw)
def t_done(*a, **kw): return _submod('ledger').t_done(*a, **kw)
def t_list(*a, **kw): return _submod('ledger').t_list(*a, **kw)
def t_load(*a, **kw): return _submod('ledger').t_load(*a, **kw)
def t_num(*a, **kw): return _submod('ledger').t_num(*a, **kw)
def t_status(*a, **kw): return _submod('ledger').t_status(*a, **kw)
def task_tokens_add(*a, **kw): return _submod('ledger').task_tokens_add(*a, **kw)
def tokens_report(*a, **kw): return _submod('reporting').tokens_report(*a, **kw)
# ==== end lazy-loaded submodules ====

def main():
	args = sys.argv[1:]
	if not args:
		sys.exit(usage_text())
	cmd = args[0]
	if cmd in ("-h", "--help"):
		print(usage_text())
		sys.exit(0)
	if cmd == "help":
		sys.exit(help_command(args[1] if len(args) > 1 else None))
	if cmd == "plugin-api":
		sys.exit(plugin_api_cheatsheet())
	if cmd == "install":	# 10.0.0: install PROJECT [--dry-run]
		rest = [a for a in args[1:] if a != "--dry-run"]
		if len(rest) != 1 or rest[0].startswith("-"):
			sys.stderr.write("usage: master.py install PROJECT [--dry-run]\n  missing or wrong: PROJECT (the project folder)\n")
			sys.exit(2)
		sys.exit(install_kit(rest[0], dry="--dry-run" in args))
	if cmd == "migrate":	# 10.0.0: migrate [--from DIR] [--update-settings] [--dry-run]
		rest = [a for a in args[1:] if a not in ("--dry-run", "--update-settings")]
		src = None
		if rest[:1] == ["--from"] and len(rest) == 2:
			src = rest[1]
		elif rest:
			sys.stderr.write("usage: master.py migrate [--from DIR] [--update-settings] [--dry-run]\n  missing or wrong: %s\n" % " ".join(rest))
			sys.exit(2)
		sys.exit(migrate(src, update_settings="--update-settings" in args, dry="--dry-run" in args))
	if cmd == "plugins":	# 9.10.0: plugins [--check]
		sys.exit(plugins_cmd("--check" in args[1:]))
	if cmd in ("prompt-hook", "post-hook", "session-hook", "event-hook"):	# 10.1.0: plugin hooks; fail open, always exit 0
		try:
			{"prompt-hook": prompt_hook, "post-hook": post_hook, "session-hook": session_hook, "event-hook": event_hook}[cmd]()
		except Exception:
			pass
		sys.exit(0)
	if cmd == "post" and len(args) >= 2 and args[1] != "--from":	# T80: --from defaults to the verified master name
		me = _default_sender()
		if me:
			args[1:1] = ["--from", me]
	if cmd not in ("hook", "agent-hook", "stop-hook"):
		plugin_report()	# 9.10.0: one line per failed/skipped plugin (stderr)
	if plugin_command(cmd, args[1:]):
		return
	usage_gate(cmd, args[1:])
	if tooling_main(cmd, args[1:]):
		return
	if cmd == "claim" and len(args) == 2:
		claim(args[1])
	elif cmd == "status":
		status()
		plugin_print("status")
	elif cmd == "who":
		# who [--me NAME]: live master's name. No live master -> youngest repo session is elected; if that is the
		# caller and --me is given, it claims at once. Exit 0 = name printed, 3 = elected but unnamed, 1 = no session.
		me_name = args[2] if len(args) == 3 and args[1] == "--me" else None
		lock = live_lock()
		if not lock:
			print("NONE")
			sys.exit(1)
		if owner_state(lock) != "alive":
			print("UNKNOWN (cannot verify master process, retry with host process access)")
			sys.exit(4)
		if not lock.get("name") and me_name and lock["pid"] == session_pid():
			claim(me_name)
			return
		print(lock_label(lock))
		if not lock.get("name"):
			print("-> SendMessage the ListAgents row with the most recent 'started' (youngest): "
			      + msg("elected"))
			sys.exit(3)
	elif cmd == "post" and len(args) >= 4 and args[1] == "--from":
		rest = list(args[3:])
		to_target = None
		if len(rest) >= 2 and rest[0] == "--to":
			to_target = rest[1]
			rest = rest[2:]
		if not rest or rest[0].startswith("-"):	# 9.3.0: an unknown flag is a usage error, not the post text
			sys.exit('usage: master.py post --from NAME [--to TARGET] "TEXT"  (unknown flag ' + (rest[0] if rest else "--to") + '; nothing posted)')
		post(args[2], " ".join(rest), to=to_target)
	elif cmd == "proc-add" and len(args) >= 5 and args[1] == "--from":
		opts = {}
		rest = args[5:]
		while len(rest) >= 2 and rest[0] in ("--log", "--status"):
			opts[rest[0][2:]] = rest[1]
			rest = rest[2:]
		proc_add(args[2], int(args[3]), args[4], **opts)
	elif cmd == "agent-add" and len(args) in (7, 9) and args[1] == "--from" and args[5] == "--status" and (len(args) == 7 or args[7] == "--task"):
		tasks = parse_tasks(args[8]) if len(args) == 9 else None	# 10.2.0
		load_warnings(skip_agent=args[3])
		agent_add(args[2], args[3], args[4], args[6], tasks=tasks)
	elif cmd == "agent-done" and len(args) >= 2:
		opts = {}
		rest = args[2:]
		while len(rest) >= 2 and rest[0] in ("--tokens", "--model", "--kind", "--task", "--seconds", "--duration-ms", "--files", "--plus", "--minus", "--assets"):
			opts[rest[0][2:].replace("-", "_")] = rest[1]
			rest = rest[2:]
		agent_done(args[1], **opts)
	elif cmd == "tokens":
		tokens_report(args[args.index("--days") + 1] if "--days" in args else None)
	elif cmd == "procs":
		procs_list("--all" in args)
	elif cmd == "proc-wait":
		proc_wait([int(a) for a in args[1:]])
	elif cmd == "inbox":
		rec = args[args.index("--for") + 1] if "--for" in args and args.index("--for") + 1 < len(args) else None
		inbox(recipient=rec, full="--full" in args)
	elif cmd == "ack" and len(args) == 2:
		ack(int(args[1]))
	elif cmd == "am-i":
		owner = master_blocks(session_pid())
		print("yes" if not owner else f"no, master is {owner}")
		sys.exit(0 if not owner else 1)
	elif cmd == "hook":
		try:
			sys.exit(hook())
		except SystemExit:
			raise
		except Exception:
			sys.exit(0)
	else:
		sys.exit(unknown_command_text(cmd))


if __name__ == "__main__":
	main()
