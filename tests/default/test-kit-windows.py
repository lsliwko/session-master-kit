"""Windows behavior with a simulated process table and byte locks."""
import types
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from windows_fixture import ENV, FAIL, T, load_master, ok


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


if __name__ == "__main__":
	mock_tests()
	print("ALL PASS" if not FAIL[0] else "SOME FAILED")
	sys.exit(FAIL[0])
