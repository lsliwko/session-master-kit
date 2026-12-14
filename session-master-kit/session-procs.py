#!/usr/bin/env python3
"""List work processes left by a Claude session before closing it (INSTRUCTIONS.md of the session-master kit). macOS, Linux, Windows.

Usage: python3 -I session-master-kit/session-procs.py SESSION_PID [JOB ...]
  SESSION_PID = the old session's `claude` process.
  JOB = agent job names (status file names, e.g. my-job-20261201); also finds DETACHED processes
        (parent 1 / parent gone) whose command line or environment mentions <JOB> (any env/command mention).
Prints descendants of the session (minus its own MCP servers) and orphaned project work processes. Exit 0 = nothing left, 1 = something left,
2 = usage. Environment text of other processes: macOS `ps eww`, Linux /proc/PID/environ, Windows none (command line only; known limit).
"""
import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("master", os.path.join(HERE, "master.py"))
M = importlib.util.module_from_spec(_spec)
_prev_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_spec.loader.exec_module(M)
sys.dont_write_bytecode = _prev_bytecode

WORK = ("java", "python", "caffeinate", "systemd-inhibit", "curl", "nohup", ".sh", "node", "master-keep-awake")


def env_text(pid, cmd):
	"""Command line plus environment text of a process (the environment only where it can be read)."""
	if M.is_windows():
		return cmd
	if M._has_proc():
		try:
			with open("/proc/%d/environ" % pid, "rb") as f:
				return cmd + " " + f.read().decode("utf-8", "replace").replace("\0", " ")
		except OSError:
			return cmd
	try:
		return subprocess.run(["ps", "eww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout
	except Exception:
		return cmd


def fmt_age(s):
	"""Format seconds as H:MM:SS."""
	h, r = divmod(int(s), 3600)
	m, sec = divmod(r, 60)
	return f"{h}:{m:02d}:{sec:02d}"


def main(argv):
	"""Print the descendants of the session process and the orphaned processes of the given jobs; exit 0 when nothing is left, 1 otherwise, 2 on bad usage."""
	if not argv:
		print(f"usage: {sys.argv[0]} SESSION_PID [JOB ...]")
		return 2
	try:
		pid, jobs = int(argv[0]), argv[1:]
	except ValueError:
		print(f"usage: {sys.argv[0]} SESSION_PID [JOB ...]")
		return 2
	rows = M.proc_rows()
	byp = {r["pid"]: r for r in rows}
	kids = {}
	for r in rows:
		kids.setdefault(r["ppid"], []).append(r["pid"])
	found = False
	if pid in byp:
		queue, allp = [pid], []
		while queue:  # descendants, breadth-first
			p = queue.pop(0)
			for c in kids.get(p, []):
				if c != p and c not in allp:
					queue.append(c)
					allp.append(c)
		mine, a = set(), os.getpid()  # this checker's own process chain (a session checking itself: its shell is a child too)
		while a > 1 and a not in mine:
			mine.add(a)
			a = byp[a]["ppid"] if a in byp else 0
		for c in allp:
			if c in mine:
				continue
			r = byp[c]
			if "mcp" in r["cmd"]:  # the session's own MCP servers
				continue
			print(f"CHILD  {c}  {fmt_age(r['age'])}  {r['cmd'][:160]}")
			found = True
	else:
		print(f"session process {pid} is gone")
	# detached work (parent 1 / parent gone): project processes; match job names when given
	project = M.PROJECT
	for r in rows:
		orphan = (r["ppid"] not in byp) if M.is_windows() else (r["ppid"] == 1)
		if not orphan or r["pid"] == os.getpid() or not any(w in r["cmd"] for w in WORK):
			continue
		env = env_text(r["pid"], r["cmd"])
		if jobs:
			if not any(j in env for j in jobs):
				continue
		elif os.path.normcase(project) not in os.path.normcase(env):
			continue
		print(f"DETACHED  {r['pid']}  {r['cmd'][:160]}")
		found = True
	if found:
		return 1
	print("no work processes left")
	return 0


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
