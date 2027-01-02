"""Stop only verified runs of this installation. Never signal the session recorded as owner."""
import os
import re
import sys
import time

from smk.agents import status_files
from smk.base import identity, timefmt
from smk.base import platform_compat as PC
from smk.jobqueue import service, starts, store
from smk.session import home, locking, master_lock, processes, running


def protected():
	"""Protect this invocation, its entire parent chain, the session and the current master."""
	found = {processes.session_pid(), (master_lock.read_lock() or {}).get("pid")}
	pid = os.getpid()
	while pid and pid > 1 and pid not in found:
		found.add(pid)
		pid = (PC.fresh_process_row(pid) or {}).get("ppid")
	return found


def master_command(pid, action):
	"""Match the installed script in interpreter position, including relative launches from the project."""
	row = PC.fresh_process_row(pid) or {}
	cmd = row.get("cmd", "").replace("\0", " ")
	script = os.path.join(home.KIT_DIR, "master.py")
	paths = {script, os.path.realpath(script)}
	cwd = PC.proc_cwd(pid)
	if cwd:
		try:
			rel = os.path.relpath(script, cwd)
			paths.update((rel, "." + os.sep + rel))
		except ValueError:
			pass
	exe = r'(?i:"?(?:(?:[^\s"]+[/\\])?(?:pythonw?[\d.]*|pypy[\d.]*)(?:\.exe)?|%s)"?)' % re.escape(sys.executable)
	return any(re.match(r'^' + exe + r'\s+(?:-I\s+)?"?' + re.escape(p) + r'"?\s+' + re.escape(action) + r'(\s|$)', cmd) for p in paths)


def state(pid, start):
	"""Ignore an exited child awaiting collection, and distinguish pid reuse from an unreadable row."""
	if not pid:
		return "dead"
	if type(pid) is not int or pid <= 1:
		return "unknown"
	return "dead" if PC.pid_zombie(pid) is True else identity.identity_state(pid, start)


def terminate(pid, start, matches, *, group=False):
	"""Verify the recorded incarnation and its ownership again before each signal."""
	excluded = protected()
	def owned(target):
		return target == pid and pid not in excluded and matches() and state(pid, start) == "alive"
	if state(pid, start) == "dead":
		return "already down"
	if not owned(pid):
		raise OSError("pid %s ownership unconfirmed, left alone" % pid)
	if not PC.stop_process_wait(pid, grace=5, still_owned=owned, group=group) and (group or state(pid, start) != "dead"):
		raise OSError("pid %s exit unconfirmed" % pid)
	return "stopped pid %s" % pid


def agents():
	"""Only launcher-owned runs. External registrations and provider-native IDs never authorize a signal."""
	for row in running.read_procs():
		if row.get("kind") == "agent" and not row.get("archived") and not row.get("external") and row.get("run_id") and row.get("agent_run"):
			yield row


def _same(row, key):
	"""Check live registry and command or worker environment, independent of the owner pid."""
	pid = row[key + "_pid"]
	if pid == row.get("pid") or not any(all(r.get(k) == row.get(k) for k in ("agent", "run_id", key + "_pid", key + "_lstart")) for r in agents()):
		return False
	if key == "launcher":
		return master_command(pid, "agent-run")
	proc = PC.fresh_process_row(pid) or {}
	env = PC.process_environment(pid, "").split()
	return ("SESSION_MASTER_RUN_ID=" + row["run_id"] in env and "SMK_AGENT_JOB=" + row["agent"] in env
	        or proc.get("ppid") == row.get("launcher_pid") and state(row.get("launcher_pid"), row.get("launcher_lstart")) == "alive"
	        and _same(row, "launcher"))


def _mark(row):
	"""Keep a completed result, otherwise end the interrupted run with resumable user-stop status."""
	with open(master_lock.GUARD, "a+") as guard:
		locking.lock_ex(guard)
		rows = running.read_procs()
		entry = next((r for r in rows if r.get("run_id") == row["run_id"] and r.get("agent") == row["agent"]), None)
		if not entry or entry.get("archived") or entry.get("external"):
			raise OSError("run changed")
		if any(state(entry.get(k + "_pid"), entry.get(k + "_lstart")) != "dead" for k in ("launcher", "worker")):
			raise OSError("run not confirmed stopped")
		path = status_files.status_abspath(entry, strict=True)
		if path and status_files.status_final(path):
			return
		line = "STATUS: STOPPED by user"
		if path:
			with PC.protected_append(status_files.registered_status(path, entry)) as f:
				f.seek(0, os.SEEK_END)
				f.seek(max(0, f.tell() - 8192))
				nl = b"\r\n" if b"\r\n" in f.read(8192) else b"\n"
				f.write(nl + line.encode() + nl)
		entry.update(final=line, outcome="STOPPED", ended=timefmt.format_local(), done=True)
		running.write_procs(rows)


def stop_agents(out):
	"""A launcher gets the first opportunity to settle its own worker."""
	for row in list(agents()):
		job, stopped = row["agent"], False
		# Windows has no worker environment proof after the launcher is gone.
		for key in (("worker", "launcher") if PC.is_windows() else ("launcher", "worker")):
			pid, start = row.get(key + "_pid"), row.get(key + "_lstart")
			if state(pid, start) == "dead":
				continue
			try:
				result = terminate(pid, start, lambda: _same(row, key), group=PC.is_windows() and key == "worker")
				out.append("agent %s %s %s" % (job, key, result))
				stopped = True
			except Exception as ex:
				out.append("agent %s %s not stopped: %s" % (job, key, ex))
				if PC.is_windows():
					break
		if stopped:
			try:
				_mark(row)
				out.append("continue with master.py brief %s --continue" % job)
			except Exception as ex:
				out.append("half done: look here first: %s (%s)" % (job, ex))


def ours(job):
	"""The machine queue can be shared by unrelated installations."""
	return store.origin(job) == os.path.realpath(os.path.dirname(home.KIT_DIR))


def suspend():
	"""Commit holds and cancellation intent before any launcher can exit and be retried."""
	def change(data):
		for j in data["jobs"]:
			if ours(j):
				store.suspend(j)
	# Retire-old can import these after the final hold and after the marker goes.
	for folder in store.old_folders():
		path = os.path.join(folder, "queue.json")
		if os.path.isfile(path):
			def hold_old(data):
				from smk.jobqueue import queue_text
				legacy = {id(j) for j in data["jobs"] if "schema" not in j}
				queue_text.restore(data)
				waiting = [j for j in data["jobs"] if j["state"] == "waiting" and ours(j)]
				for j in waiting:
					store.suspend(j)
				return queue_text.persist(data, legacy) if waiting else None
			PC.state_files().update_json(path, hold_old)
	if any(ours(j) and j["state"] not in store.FINAL for j in store.load()["jobs"]):
		store.update(change)


def pending():
	"""An inaccessible host retains its cancellation order until the runner confirms exit."""
	return [j for j in store.load()["jobs"] if ours(j) and (store.needs_exit(j) or j.get("end_works"))]


def stop_jobs(out):
	"""Use the normal supervisor protocol on local and remote hosts, even with the service down."""
	runners, cfg = store.settings()
	places = {r["name"]: r for r in runners}
	places[starts.PLACE] = {"name": starts.PLACE, "local": True}
	for j in pending():
		if not store.needs_exit(j):
			continue
		name, number = j["machine"], j["id"]
		try:
			worker = service.Worker(places[name], dict(cfg, timeout=min(10, cfg["timeout"])))
			try:
				worker.link.deadline = until = time.monotonic() + 15
				worker.link.open()
				while time.monotonic() < until:
					current = next((r for r in pending() if r["run"] == j["run"]), None)
					if not current or not store.needs_exit(current):
						break
					worker.follow(current)
					if not any(r["run"] == j["run"] and store.needs_exit(r) for r in pending()):
						break
					time.sleep(0.2)
				else:
					raise OSError("exit not confirmed")
			finally:
				worker.link.close()
			out.append("queue %s on %s stopped, review after resume" % (number, name))
		except Exception as ex:
			out.append("queue %s on %s not stopped, cancellation pending (%s)" % (number, name, ex))
	# A reservation can declare work on machines other than its own.
	left = [j for j in store.load()["jobs"] if ours(j) and j.get("end_works")]
	for name in sorted({r[0] for j in left for r in j["end_works"]}):
		try:
			worker = service.Worker(places[name], cfg)
			try:
				worker.link.deadline = time.monotonic() + 15
				worker.link.open()
				worker.end_left(left)
			finally:
				worker.link.close()
		except Exception as ex:
			out.append("declared work on %s not stopped (%s)" % (name, ex))
