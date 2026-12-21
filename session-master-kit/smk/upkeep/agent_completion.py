"""Conservative maintenance of inactive agent records. Folder removal belongs to work_sweep."""
import os
import re

from smk.base import platform_compat as PC, timefmt


def successors(entry, rows):
	"""Find explicit, same-project successors by the predecessor's status path."""
	from smk.agents import status_files
	path = status_files.status_abspath(entry.get("status"))
	if not path:
		return []
	key = PC.path_key(path)
	return [other for other in rows if other.get("kind") == "agent" and other.get("agent") != entry.get("agent")
	        and other.get("project_id", "home") == entry.get("project_id", "home")
	        and any(PC.path_key(status_files.status_abspath(p)) == key for p in other.get("continues") or [])]


def active(entry, commands):
	"""Check worker and launcher identity and commands naming the job's files."""
	from smk.agents import status_files
	from smk.session import processes
	# The registry's pid and lstart identify the owning session.
	for prefix in ("worker_", "launcher_"):
		pid = entry.get(prefix + "pid")
		if pid and processes.owner_state(dict(pid=pid, lstart=entry.get(prefix + "lstart"))) != "dead":
			return True
	paths = (entry.get("work_dir"), status_files.status_abspath(entry.get("status")), entry.get("brief_path"))
	return any(p and PC.names_path(commands, p) for p in paths)


def policy(config):
	"""Read optional job holds from maintenance.agents."""
	maintenance = config.get("maintenance")
	raw = maintenance.get("agents") if isinstance(maintenance, dict) else None
	return raw if isinstance(raw, dict) else {}


def reason(entry, rows, closed, now):
	"""Return a close reason only for a stable report or an abandoned registration."""
	from smk.agents import status_files
	path = status_files.status_abspath(entry.get("status"))
	if path:
		if not os.path.isfile(path) or os.path.realpath(path) != os.path.abspath(path):
			return None
		stamp = os.stat(path).st_mtime
	else:
		stamp = timefmt.parse_local(entry.get("added"))
	if not stamp:
		return None
	age = now - max(stamp, timefmt.parse_local(entry.get("added")) or 0)
	if age < 1800:
		return None
	from smk.agents import registry
	state = registry.agent_state(entry)
	line = PC.latest_agent_status(path, decorated=True) or ""
	done = bool(entry.get("tasks")) and closed.issuperset(entry["tasks"])
	if state == "HANDOFF":
		return "handoff" if done or successors(entry, rows) else None
	if state == "DONE":
		return "done" if not entry.get("done") and (done or age >= 7200) else None
	if state in ("BLOCKED", "WAITING", "PAUSED", "CANCELLED"):
		return None
	if state in ("FAILED", "PARTIAL"):
		return "failed" if age >= 86400 else None
	if line or entry.get("done") or (not entry.get("pid") and not entry.get("worker_exit") and not entry.get("ended")):
		return None
	return "quiet" if age >= 86400 else None


def run(master, dry, now):
	"""Plan under the registry guard, then release claims and notify once per retired job."""
	from smk.agents import registry, results, status_files
	from smk.session import inbox, locking
	sweep = master._submod("work_sweep")
	ctx = sweep.Context(now=now)
	if ctx.keep_error or ctx.task_error or ctx.copy_error:
		return [], ["agent completion skipped: " + (ctx.keep_error or ctx.task_error or ctx.copy_error)]
	actions, pending = [], []

	def listing():
		"""Command lines of all processes, one per line."""
		return "\n".join(p.get("cmd") or "" for p in PC.list_processes())
	early = listing()	# read before GUARD; a job is closed only after a second read under GUARD
	with locking.master_guard(master.GUARD, dry):
		if not dry and master.master_blocks(master._submod("archiver")._caller_pid(), locked=True):
			return [], ["agent completion blocked by master lock"]
		rows = master.read_procs()
		agents = [e for e in rows if e.get("kind") == "agent" and not e.get("archived")]
		for e in agents:
			raw = e.get("status") or ""
			clean = status_files.clean_status_path(raw)
			if clean != raw and registry.set_status_path(e, clean, rows):
				actions.append("repair status path for " + e["agent"])
		commands, fresh = (early, False) if agents else ("", True)
		for e in agents:
			job = e["agent"]
			why = reason(e, rows, ctx.closed_tasks, now)
			if not why or not commands or active(e, commands) or any(
				p.get("owner") in (job, e.get("agent_id") or job) or (e.get("status") and p.get("status") == e["status"])
				for p in ctx.procs):
				continue
			if not fresh:	# a process started after the early read must still keep its job
				commands, fresh = listing(), True
				if not commands or active(e, commands):
					continue
			if sweep.keep_reason(ctx, job, [e]) or any(
				sweep._copy_reason(ctx, name, copy, copy["path"]) for name, copy in ctx.copies.items()
				if master._job_key(name) == master._job_key(job) and copy.get("path") and os.path.lexists(copy["path"])):
				continue
			if why != "done":
				e.update(archived=timefmt.format_local(now), held=why,
				         held_status=PC.latest_agent_status(status_files.status_abspath(e.get("status")), decorated=True))
			actions.append(f"close {job} ({why})")
			pending.append((e, why))
		if actions and not dry:
			master.write_procs(rows)
	if dry:
		return ["would " + a for a in actions], []
	for e, why in pending:
		job = e["agent"]
		ended = results.finish_agent(job, "status file" if why == "done" else "archived", decorated=True, expected=e)
		if ended and why in ("failed", "quiet"):
			inbox.post("maintenance", f"{job} archived ({why}), work held for review", quiet=True, project_id=e.get("project_id"))
	return actions, []
