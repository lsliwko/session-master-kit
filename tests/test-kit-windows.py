#!/usr/bin/env python3
"""Session-master kit 9.1.0: Windows-path tests, no bash needed (Python 3.8+, stdlib only).
Usage: python test-kit-windows.py KIT_FOLDER_OR_ZIP [--real | --mock]
  --real  (default on Windows): runs the real thing: lock, process table, session-pid fallback, keep-awake, q-add/t-add, hook pipes, after-demo.
  --mock  (default elsewhere): runs the Windows code paths on any OS with sys.platform monkeypatched (fake msvcrt, fake process table).
Prints PASS/FAIL lines and ALL PASS / SOME FAILED (exit 0/1). Touches nothing outside its temp folder."""
import atexit
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import zipfile

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
MODE = "real" if "--real" in sys.argv else "mock" if "--mock" in sys.argv else ("real" if sys.platform == "win32" else "mock")
FAIL = [0]


def ok(cond, what):
	"""Print a PASS or FAIL line for COND and count the failures."""
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		FAIL[0] = 1


T = tempfile.mkdtemp(prefix="kit9win-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
P = os.path.join(T, "proj")
os.makedirs(os.path.join(P, ".claude"))
os.makedirs(os.path.join(P, "docs", "agent-status"))
src = ARGS[0]
if os.path.isdir(src):
	shutil.copytree(os.path.join(src, "session-master-kit"), os.path.join(P, "session-master-kit"),
	                ignore=shutil.ignore_patterns("__pycache__", "session-master-config.json", "plugins", "briefs"))
	for n in ("examples/hooks/claude.settings.hooks.example.json", "examples/hooks/claude.settings.hooks.windows.example.json", "session-master-config.json"):
		if os.path.exists(os.path.join(src, n)):
			shutil.copy(os.path.join(src, n), P)
else:
	zipfile.ZipFile(src).extractall(P)
MASTER = os.path.join(P, "session-master-kit", "master.py")
STATE = os.path.join(T, "state")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_QUESTIONS_FILE=os.path.join(T, "q.md"),
           MASTER_TASKS_FILE=os.path.join(T, "t.md"), AFTER_DEMO_POLL="0.5")
ENV.pop("CLAUDE_SESSION_PID", None)
PY = sys.executable


def M(*a, stdin=None, env=None):
	"""Run master.py with the arguments A; return (exit code, output)."""
	r = subprocess.run([PY, "-I", MASTER] + list(a), input=stdin, capture_output=True, text=True, env=env or ENV, timeout=120)
	return r.returncode, r.stdout + r.stderr


def sleeper(sec=60):
	"""Start a Python process that sleeps SEC seconds."""
	return subprocess.Popen([PY, "-c", "import time;time.sleep(%d)" % sec], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def load_master(env):
	"""Import master.py as a module (PROJECT/STATE from the process env, so set env first)."""
	os.environ.update(env)
	spec = importlib.util.spec_from_file_location("master_under_test", MASTER)
	m = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(m)
	return m


def real_tests():
	"""Run the checks that need the real platform."""
	print("== real tests on", sys.platform)
	rc, out = M("platform-check")
	ok(rc == 0, "platform-check exit 0")
	print(out.rstrip())
	m = load_master(ENV)
	# lock held by ANOTHER process
	holder = subprocess.Popen([PY, "-I", "-c",
	                           "import importlib.util,sys,time\nsp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\n"
	                           "f=open(sys.argv[2],'a+');m.lock_ex(f);print('held',flush=True);time.sleep(3)", MASTER, os.path.join(T, "x.lock")],
	                          stdout=subprocess.PIPE, env=ENV, text=True)
	ok(holder.stdout.readline().strip() == "held", "lock: child process holds the lock")
	f = open(os.path.join(T, "x.lock"), "a+")
	ok(not m.lock_try(f), "lock: other process holds it -> lock_try False")
	holder.wait()
	ok(m.lock_try(f), "lock: free after the holder ended")
	m.lock_un(f)
	f.close()
	# process listing
	s = sleeper()
	time.sleep(0.5)
	r = m.proc_row(s.pid)
	ok(bool(r) and "time.sleep" in r["cmd"] and r["start"] not in ("", "0"), "process table: child found with command line + start time")
	ok(any(x["pid"] == s.pid for x in m.proc_rows()), "process table: child in the full list")
	if m.PC.is_windows():
		ok(m.PC._win_start(s.pid) == r["start"], "process table: the Win32 start time equals the listed one (%s, %s)" % (m.PC._win_start(s.pid), r["start"]))
	ok(r["ppid"] == os.getpid(), "process table: parent of the child")
	ok(m.is_detached(os.getpid()) in (True, False), "is_detached runs")
	# session-pid fallback: no claude ancestor -> $CLAUDE_SESSION_PID
	base = m.session_pid()
	if base is None:
		ok(True, "session_pid: no claude ancestor -> None")
		os.environ["CLAUDE_SESSION_PID"] = str(s.pid)
		ok(m.session_pid() == s.pid, "session_pid: $CLAUDE_SESSION_PID fallback (live pid)")
		del os.environ["CLAUDE_SESSION_PID"]
	else:
		ok(True, "session_pid: claude ancestor found (pid %d); fallback not testable here" % base)
	m.terminate(s.pid)
	s.wait(timeout=10)
	m._WIN_CACHE[0] = 0
	ok(not m.alive(s.pid), "terminate: child gone")
	# keep-awake
	rc, out = M("caffeine", "1")
	print(out.strip())
	rc2, out2 = M("caffeine", "status")
	ok("on until" in out2, "keep-awake: status on")
	pid = json.load(open(os.path.join(STATE, "caffeine.json")))["pid"]
	time.sleep(1.5)
	ok(subprocess.run([PY, "-I", "-c", "import importlib.util,sys\nsp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\nsys.exit(0 if m.keepawake_alive(int(sys.argv[2])) else 1)", MASTER, str(pid)], env=ENV).returncode == 0,
	   "keep-awake: process alive and recognised")
	M("caffeine", "stop")
	time.sleep(2.5)
	ok(subprocess.run([PY, "-I", "-c", "import importlib.util,sys\nsp=importlib.util.spec_from_file_location('m',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)\nsys.exit(1 if m.alive(int(sys.argv[2])) else 0)", MASTER, str(pid)], env=ENV).returncode == 0,
	   "keep-awake: stopped")
	# q-add / t-add
	ok("added Q1: first" in M("q-add", "--title", "first", "is it ok?")[1], "q-add")
	ok("added T1: ship" in M("t-add", "--title", "ship", "--source", "TODO", "release")[1], "t-add")
	ok("T1" in M("t-list")[1], "t-list")
	# hook pipes with a live OTHER master
	other = sleeper()
	os.makedirs(STATE, exist_ok=True)
	json.dump({"name": "other-master", "pid": other.pid, "since": "2026-12-07 10:00:00"}, open(os.path.join(STATE, "master.json"), "w"))
	for path in (os.path.join(P, "docs", "open-tasks.md"), P + "\\docs\\open-questions.md", P + "\\docs\\handover.md"):
		rc, _ = M("hook", stdin=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": path}}))
		ok(rc == 2, "hook blocks Edit of " + path[-28:])
	rc, _ = M("hook", stdin=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": os.path.join(P, "README.md")}}))
	ok(rc == 0, "hook allows other files")
	rc, out = M("t-add", "--title", "x", "y")
	ok("BLOCKED (master lock)" in out, "t-add blocked for non-master")
	other.terminate()
	other.wait()
	m._WIN_CACHE[0] = 0
	# agent-hook pipe test
	open(os.path.join(P, "docs", "agent-status", "job-a.md"), "w").write("Hard rules read: docs/hard-rules.md\n- step one\n")
	rc, _ = M("agent-hook", stdin=json.dumps({"tool_name": "Agent", "tool_input": {"description": "job a", "prompt": "Status file: docs/agent-status/job-a.md"},
	                                         "tool_response": {"status": "async_launched", "agentId": "abc123"}}))
	ok(rc == 0 and "job-a" in M("procs")[1], "agent-hook registered job-a")
	rc, _ = M("stop-hook", stdin="garbage")
	ok(rc == 0, "stop-hook fails open")
	# after-demo with a PID, shell command through cmd.exe / sh
	w = sleeper(3)
	done = os.path.join(T, "ran.txt")
	rc, out = M("after-demo", "--pid", str(w.pid), "echo ran> " + '"' + done + '"')
	ok(rc == 0 and "queued #1" in out, "after-demo queued")
	w.wait()
	for _ in range(60):
		if os.path.exists(done):
			break
		time.sleep(0.5)
	ok(os.path.exists(done), "after-demo watcher ran the command after the PID ended")
	time.sleep(2)
	ok("queue empty" in M("after-demo-list")[1], "after-demo queue empty afterwards")
	# session-procs.py
	rc, out = subprocess.run([PY, "-I", os.path.join(P, "session-master-kit", "session-procs.py")], capture_output=True, text=True).returncode, ""
	ok(rc == 2, "session-procs.py without args -> exit 2")


class FakeCompleted:
	"""Stand-in for subprocess.CompletedProcess."""
	def __init__(self, stdout=b"", returncode=0):
		"""Store STDOUT and RETURNCODE."""
		self.stdout = stdout
		self.returncode = returncode


def mock_tests():
	"""Run the checks of the Windows code paths against mocked system calls."""
	print("== mock tests (Windows paths on", sys.platform, ")")
	m = load_master(ENV)
	m.PC.PLATFORM = "win32"
	m.PC._win_start = lambda pid: None	# the listing decides, its processes do not exist
	ok(m.PC.is_windows(), "monkeypatched PLATFORM = win32")
	# quoted command lines
	cl = '"C:\\Users\\X User\\AppData\\Roaming\\npm\\claude.exe" --resume abc'
	ok(m.exe_name(cl) == "claude" and m.is_claude_cmd(cl), "exe_name/is_claude_cmd: quoted claude.exe with spaces")
	ok(m.is_claude_cmd('"C:\\Program Files\\nodejs\\node.exe" C:\\Users\\X\\AppData\\Roaming\\npm\\node_modules\\@anthropic-ai\\claude-code\\cli.js'),
	   "is_claude_cmd: node running claude-code")
	ok(not m.is_claude_cmd('"C:\\Program Files\\nodejs\\node.exe" C:\\proj\\server.js'), "is_claude_cmd: other node script is not claude")
	ok(not m.is_claude_cmd("C:\\Windows\\System32\\cmd.exe /c claude"), "is_claude_cmd: cmd.exe /c claude is not the CLI")
	ok(m.cmd_tokens('"C:\\a b\\java.exe" -jar x.jar') == ["C:\\a b\\java.exe", "-jar", "x.jar"], "cmd_tokens: quote-aware")
	ok(m.detach_kwargs() == {"creationflags": 0x08 | 0x200 | 0x08000000}, "detach_kwargs: Windows creationflags")
	# process table
	calls = []
	table = [{"p": 100, "pp": 4, "c": cl, "s": 1700000000}, {"p": 200, "pp": 100, "c": "C:\\Windows\\System32\\cmd.exe", "s": 1700000100},
	         {"p": 300, "pp": 999, "c": "", "s": 0}]
	def fake_table():
		"""Fake Win32 process table: count the call and return rows of TABLE."""
		calls.append(1)
		return [{"pid": d["p"], "ppid": d["pp"], "cmd": d["c"], "start": str(d["s"]), "age": 0} for d in table]
	real_run, real_table = m.subprocess.run, m.PC._rows_win_api
	m.PC._rows_win_api = fake_table
	m._WIN_CACHE[0] = 0
	rows = m.proc_rows()
	ok(len(rows) == 3 and rows[0]["pid"] == 100 and rows[0]["start"] == "1700000000", "process table read")
	n = len(calls)
	m.proc_row(100)
	m.alive(200)
	ok(len(calls) == n, "process table cached within one invocation (1 read)")
	ok(m.ps(200) == (100, "C:\\Windows\\System32\\cmd.exe"), "ps(): ppid + command")
	ok(m.session_pid(200) == 100, "session_pid: walks up to the claude.exe ancestor")
	ok(m.is_detached(300) and not m.is_detached(200), "is_detached: parent missing = detached")
	ok(m.proc_cwd(100) is None, "proc_cwd: None on Windows")
	# repo_sessions: no cwd -> command-line match
	m._WIN_CACHE[0] = 0
	table[:] = [{"p": 11, "pp": 1, "c": '"C:\\bin\\claude.exe" --cwd ' + m.REPO, "s": 1700000000},
	            {"p": 12, "pp": 1, "c": '"C:\\bin\\claude.exe" --cwd D:\\other', "s": 1700000000}]
	ok([p for _, p in m.repo_sessions()] == [11], "repo_sessions: command-line fallback without cwd")
	# busy rules, case-insensitive exe
	m._WIN_CACHE[0] = 0
	table[:] = [{"p": 21, "pp": 1, "c": '"C:\\jdk\\bin\\Java.exe" -cp x com.Game', "s": 1700000000}]
	m.BUSY_RULES = [{"exe": "java", "regex": "com\\.Game", "game": True}]
	ok(len(m.busy_matches()) == 1, "busy_matches: Java.exe matches rule exe=java")
	m.PC._rows_win_api = real_table
	# fake msvcrt locking
	fake = types.ModuleType("msvcrt")
	fake.LK_NBLCK, fake.LK_UNLCK = 2, 0
	state = {"locked": False, "calls": []}
	def locking(fd, mode, n):
		"""Fake msvcrt.locking: record the call and fail for a non-blocking lock when set."""
		state["calls"].append((mode, n))
		if mode == fake.LK_NBLCK:
			if state["locked"]:
				raise OSError("locked")
			state["locked"] = True
		else:
			state["locked"] = False
	fake.locking = locking
	sys.modules["msvcrt"] = fake
	with open(os.path.join(T, "g.lock"), "a+") as f1, open(os.path.join(T, "g.lock"), "a+") as f2:
		m.lock_ex(f1)
		ok(not m.lock_try(f2), "msvcrt lock: second handle refused while held")
		m.lock_un(f1)
		ok(m.lock_try(f2), "msvcrt lock: free after unlock")
		ok(all(n == 1 for _, n in state["calls"]), "msvcrt lock: always one byte")
	del sys.modules["msvcrt"]
	# run_shell / keepawake / hook path
	seen = {}
	def fake_run2(args, **kw):
		"""Fake subprocess.run: record ARGS and kwargs and return an empty success."""
		seen["args"], seen["kw"] = args, kw
		return FakeCompleted(b"", 0)
	m.subprocess.run = fake_run2
	m.os.environ.pop("MASTER_SHELL", None)
	m.run_shell("echo hi", T, None)
	ok(seen["args"] == "echo hi" and seen["kw"].get("shell") is True, "run_shell: Windows default = shell=True")
	m.os.environ["MASTER_SHELL"] = "C:\\Git\\bin\\bash.exe"
	m.run_shell("echo hi", T, None)
	ok(seen["args"] == ["C:\\Git\\bin\\bash.exe", "-c", "echo hi"], "run_shell: $MASTER_SHELL wins")
	del m.os.environ["MASTER_SHELL"]
	m.subprocess.run = real_run
	a = m.keepawake_argv(120)
	ok(a[0] == sys.executable and "SetThreadExecutionState" in a[3] and "time.sleep(120)" in a[3] and m.KEEPAWAKE_MARKER in a[3], "keepawake_argv: ctypes SetThreadExecutionState child")
	try:
		compile(a[3], "x", "exec")
		ok(True, "keepawake_argv: code compiles")
	except SyntaxError:
		ok(False, "keepawake_argv: code compiles")
	m.PC.PLATFORM = sys.platform


def main():
	"""Run the real or the mock checks selected by MODE and report the failure count."""
	try:
		if MODE == "real":
			real_tests()
		else:
			mock_tests()
	finally:
		shutil.rmtree(T, ignore_errors=True)
	print("ALL PASS" if not FAIL[0] else "SOME FAILED")
	sys.exit(FAIL[0])


main()
