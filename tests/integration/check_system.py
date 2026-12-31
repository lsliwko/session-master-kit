#!/usr/bin/env python3
"""OS process table, platform-check, keep-awake, push counter, index-watch."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import itlib
from itlib import Skip, TMP, STATE, KIT, ROOT, run, spawn, kill, free_port, temp_project, env_for, master_mod, modules, wrap


def _c_process_table():
	"""The OS process table lists this process and a spawned child with sane fields; its cwd and liveness are readable."""
	L = master_mod()
	child = spawn([sys.executable, "-I", "-c", "import time;time.sleep(60)"], cwd=TMP)
	rows = L.proc_rows()
	assert rows, "empty process table"
	me, kid = L.proc_row(os.getpid()), L.proc_row(child.pid)
	assert me and kid, "own/child row missing (%s/%s)" % (bool(me), bool(kid))
	assert L.alive(child.pid), "child not alive"
	cwd = L.proc_cwd(child.pid)
	if cwd:
		assert os.path.realpath(cwd) == os.path.realpath(TMP), "child cwd %r" % cwd
	kill(child)
	assert not L.alive(child.pid), "child still alive after terminate"
	return "%d rows, child pid %d cwd %s" % (len(rows), child.pid, "ok" if cwd else "unreadable")


def _c_platform_check():
	"""`master.py platform-check` (locks, process table, keep-awake) exits 0 on this OS."""
	proj = temp_project()
	rc, out = run([sys.executable, "-I", os.path.join(proj, "session-master-kit", "master.py"), "platform-check"], env=env_for(proj), timeout=450)
	assert rc == 0, "platform-check rc=%d %s" % (rc, out[-300:])
	return out.strip().splitlines()[-1][:100] if out.strip() else "ok"


def _c_push_counter():
	"""In a temp project: `master.py push-record` counts a push and `push-check` reports the daily limit through its exit code."""
	proj = temp_project("pushrepo")
	head = "0123456789abcdef0123456789abcdef01234567"
	master = os.path.join(proj, "session-master-kit", "master.py")
	d = os.path.join(proj, "docs")
	os.makedirs(d, exist_ok=True)
	env = env_for(proj, MASTER_QUESTIONS_FILE=os.path.join(d, "q.md"), MASTER_TASKS_FILE=os.path.join(d, "t.md"),
	              MASTER_LEDGER_FILE=os.path.join(d, "l.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1")
	rc0, out0 = run([sys.executable, "-I", master, "push-check", "--limit", "1"], env=env, cwd=proj)
	rc1, out1 = run([sys.executable, "-I", master, "push-record", head.strip()], env=env, cwd=proj)
	rc2, out2 = run([sys.executable, "-I", master, "push-check", "--limit", "1"], env=env, cwd=proj)
	assert (rc0, rc1, rc2) == (0, 0, 1), "exit codes %s: %r | %r | %r" % ((rc0, rc1, rc2), out0[-100:], out1[-100:], out2[-100:])
	return "push-check 0 -> record -> push-check 1 (%s)" % out2.strip()[:70]


def _c_index_watch():
	"""index-watch.py start / status / stop in a temp project leaves no process behind."""
	proj = temp_project()
	script = os.path.join(proj, "session-master-kit", "index-watch.py")
	env = env_for(proj, CLAUDE_RAG_DIR=os.path.join(TMP, "rag-watch"))
	pid = None
	try:
		rc, out = run([sys.executable, "-I", script, "start", "--every", "30"], env=env, cwd=proj)
		assert rc == 0, "start rc=%d %s" % (rc, out[-200:])
		deadline = time.monotonic() + 60
		while True:
			rc, out = run([sys.executable, "-I", script, "status"], env=env, cwd=proj)
			if "running pid" in out or time.monotonic() >= deadline:
				break
			time.sleep(0.1)
		assert rc == 0 and "running pid" in out, "status: " + out[-200:]
		pid = int(out.split("running pid")[1].split(",")[0])
		return out.strip()[:100]
	finally:
		rc, out = run([sys.executable, "-I", script, "stop"], env=env, cwd=proj)
		time.sleep(1)
		if pid and itlib.tkit.signal_fixture(pid, 15, script):
			raise AssertionError("watcher pid %d survived `stop`" % pid)


def _c_keep_awake():
	"""The OS keep-awake helper (caffeinate / systemd-inhibit / a Python child) starts and is killed."""
	L = master_mod()
	argv = L.keepawake_argv(30)
	if not argv:
		raise Skip("no keep-awake tool on this OS")
	if not shutil.which(argv[0]):
		raise Skip("%s not installed" % argv[0])
	p = spawn(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	time.sleep(0.5)
	assert p.poll() is None, "%s exited at once (rc=%s)" % (argv[0], p.returncode)
	kill(p)
	return "%s ran and was stopped" % argv[0]


def _c_windows():
	"""Run the real Windows process, command and hook checks outside the lock smoke test."""
	if os.name != "nt":
		raise Skip("requires Windows")
	rc, out = run([sys.executable, "-I", os.path.join(ROOT, "tests", "integration", "windows_commands.py"), ROOT],
	              env={k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "MASTER_", "CLAUDE_"))})
	if getattr(itlib, "VERBOSE", False):
		print("\n".join("  " + line for line in out.splitlines()), flush=True)
	assert rc == 0, out
	return "process table, commands and hook pipes"


def _c_system_optimisations():
	"""Real system calls of platform_optimise on a temporary folder: macOS tmutil exclusion, Windows not-content-indexed attribute (set, read, clear), disk_free everywhere."""
	import tempfile
	po = sys.modules["smk_kit_loader"].load("smk_platform_optimise_it", os.path.join(KIT, "platform_optimise.py"))
	free, total = po.disk_free(TMP)
	assert 0 < free <= total, "disk_free %r/%r" % (free, total)
	be = po.Backend()
	if not (be.backup_supported() or be.index_supported()):
		return "disk_free ok; no per-folder system call on this system"
	home = os.path.expanduser("~")
	folder = tempfile.mkdtemp(prefix="smk-optimise-", dir=home if be.backup_supported() else None)	# the default temp folder of macOS is excluded already
	try:
		if be.backup_supported():
			if be.backup_excluded(folder):
				assert be.backup_excluded(home), "new folder already excluded under an included home"
				raise Skip("disk_free ok, temporary home already excluded from Time Machine")
			be.backup_exclude(folder)
			assert be.backup_excluded(folder), "exclusion not visible"
			be.backup_include(folder)
			assert not be.backup_excluded(folder), "exclusion not removed"
			return "tmutil exclusion set, seen and removed; disk_free ok"
		assert not be.index_excluded(folder)
		be.index_exclude(folder)
		assert be.index_excluded(folder), "attribute not set"
		child = os.path.join(folder, "new-file.txt")
		with open(child, "w") as fh:
			fh.write("x")
		assert be.index_excluded(child), "a new file does not inherit the attribute"
		be.index_include(folder)
		assert not be.index_excluded(folder), "attribute not cleared"
		return "not-content-indexed attribute set, inherited by a new file, cleared; disk_free ok"
	finally:
		shutil.rmtree(folder, ignore_errors=True)


CHECKS = [("windows_commands", wrap(_c_windows)), ("process_table", wrap(_c_process_table)), ("platform_check", wrap(_c_platform_check)), ("push_counter", wrap(_c_push_counter)), ("index_watch", wrap(_c_index_watch)), ("keep_awake", wrap(_c_keep_awake)), ("system_optimisations", wrap(_c_system_optimisations))]
