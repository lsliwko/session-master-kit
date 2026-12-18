"""Real Windows processes, hooks and commands. Invoked by check_system."""
import json
import subprocess
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from windows_fixture import ENV, FAIL, M, P, PY, STATE, load_master, ok, sleeper


def check_session_pid(m, pid):
	"""Exercise the environment fallback even when a provider launched the tests."""
	with patch.object(m, "ps", return_value=None), patch.dict(os.environ):
		for provider in m.P.providers():
			for key in provider.PID_ENVS:
				os.environ.pop(key, None)
		os.environ.pop("SESSION_MASTER_PID", None)
		ok(m.session_pid() is None, "session_pid: no provider ancestor or PID variable")
		os.environ["CLAUDE_SESSION_PID"] = str(pid)
		ok(m.session_pid() == pid, "session_pid: $CLAUDE_SESSION_PID fallback (live pid)")


def real_tests():
	"""Run the checks that need the real platform."""
	print("== real tests on", sys.platform)
	m = load_master(ENV)
	rc, out = M("platform-check")
	ok(rc == 0, "platform-check exit 0")
	print(out.rstrip())
	# process listing
	s = sleeper()
	r = m.proc_row(s.pid)
	ok(bool(r) and "stdin.read" in r["cmd"] and r["start"] not in ("", "0"), "process table: child found with command line + start time")
	ok(any(x["pid"] == s.pid for x in m.proc_rows()), "process table: child in the full list")
	if m.PC.is_windows():
		ok(m.PC._win_start(s.pid) == r["start"], "process table: the Win32 start time equals the listed one (%s, %s)" % (m.PC._win_start(s.pid), r["start"]))
	ok(r["ppid"] == os.getpid(), "process table: parent of the child")
	ok(m.is_detached(os.getpid()) in (True, False), "is_detached runs")
	check_session_pid(m, s.pid)
	m.terminate(s.pid)
	s.wait(timeout=10)
	m._WIN_CACHE[0] = 0
	ok(not m.alive(s.pid), "terminate: child gone")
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
	# session-procs.py
	rc, out = subprocess.run([PY, "-I", os.path.join(P, "session-master-kit", "session-procs.py")], capture_output=True, text=True).returncode, ""
	ok(rc == 2, "session-procs.py without args -> exit 2")


if __name__ == "__main__":
	real_tests()
	sys.exit(FAIL[0])
