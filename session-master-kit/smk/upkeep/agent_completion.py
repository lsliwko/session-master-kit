"""Conservative maintenance of inactive agent records."""
import os
import re

from smk.base.binding import for_master
from smk.base import platform_compat as PC, timefmt


def successors(entry, rows):
	"""status_files.successors for the upkeep modules."""
	from smk.agents import status_files
	return status_files.successors(entry, rows)


def active(entry, commands):
	"""Check worker and launcher identity and commands naming the job's files."""
	from smk.agents import status_files
	from smk.session import processes
	# The registry's pid and lstart identify the owning session.
	for prefix in ("worker_", "launcher_"):
		pid = entry.get(prefix + "pid")
		if pid and processes.owner_state(dict(pid=pid, lstart=entry.get(prefix + "lstart"))) != "dead":
			return True
	paths = (entry.get("work_dir"), status_files.status_abspath(entry), entry.get("brief_path"))
	return any(p and PC.names_path(commands, p) for p in paths)


def policy(config):
	"""Read optional job holds from maintenance.agents."""
	maintenance = config.get("maintenance")
	raw = maintenance.get("agents") if isinstance(maintenance, dict) else None
	return raw if isinstance(raw, dict) else {}


def reason(entry, rows, closed, now):
	"""Return a close reason only for a stable report or an abandoned registration."""
	from smk.agents import status_files
	path = status_files.status_abspath(entry)
	if path:
		if not os.path.isfile(path) or os.path.realpath(path) != os.path.abspath(path):
			return None
		try:
			stamp = os.stat(path).st_mtime
		except OSError:	# moved or removed meanwhile: the next run looks again
			return None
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


def _agents(master):
	"""Return {name: [registry entries]} of the agent registry (empty when unreadable)."""
	out = {}
	try:
		for e in master.read_procs():
			if e.get("kind") == "agent" and e.get("agent"):
				out.setdefault(e["agent"], []).append(e)
	except Exception:
		pass
	return out


class _Context:
	"""Read the registries once for the completion check."""

	def __init__(self, master):
		self.master = master
		self.agents = _agents(master)
		self.keep, self.keep_error = None, None
		try:
			self.keep = master.keep_jobs(known_jobs=self.agents, strict=True)
			for job in policy(master.CONFIG).get("keep", []):
				self.keep.setdefault(job, []).append("maintenance.agents.keep")
		except Exception as ex:
			self.keep_error = str(ex) or type(ex).__name__
		self.open_tasks, self.closed_tasks, self.task_error = set(), set(), None
		try:
			_, opened, closed = master.t_load()
			self.open_tasks = {master.t_num(e) for e in opened}
			self.closed_tasks = {master.t_num(e) for e in closed}
		except Exception as ex:
			self.task_error = str(ex) or type(ex).__name__
		self.procs = []
		try:
			with master.proc_table_snapshot():
				self.procs = [e for e in master.read_procs() if e.get("kind") != "agent" and e.get("pid") is not None and master.proc_alive(e)]
		except Exception:
			pass
		from smk.copies import copies as copies_module
		from_copies = for_master(copies_module, master._submod)
		self.copies_mod = from_copies
		state, copies, error = master.PC.state_files().load_json(from_copies.registry_path(), dict)
		self.copy_error = None if state in ("ok", "missing") else error or state
		self.copies = copies or {}


def keep_reason(ctx, job, entries):
	"""Respect both the registry name and any differently named status file."""
	if ctx.keep_error is not None:
		return "keep-list cannot be computed (%s)" % ctx.keep_error
	names = {job} | {os.path.splitext(os.path.basename(e["status"]))[0] for e in entries if e.get("status")}
	why = [r for name in sorted(names) for r in ctx.master.keep_match(name, ctx.keep)]
	if why:
		return "on the keep-list (%s)" % "; ".join(why)


def _copy_reason(ctx, job, entry, path):
	"""Return a reason to keep the copy at PATH (unmerged changes, unresolved conflict, unreadable base), or None."""
	cm = ctx.copies_mod
	merge = entry.get("merge") or {}
	first = merge.get("state") != "applied"	# only an applied merge needs the whole list, to compare it with what was merged
	try:
		info = cm.copy_info(job, ctx.copies)
		changes = cm.scan_changes(info, first=first)
	except cm.MergeStop as ex:
		return "copy cannot be checked (%s)" % ex
	except Exception as ex:
		return "copy cannot be checked (%s)" % (str(ex) or type(ex).__name__)
	if not changes:
		return None
	if merge.get("state") in ("conflict", "tests-failed"):
		return "merge has an unresolved conflict or failed tests (%s)" % merge.get("state")
	if merge.get("state") == "applied" and merge.get("sha") == cm.changes_sha(changes):
		return None
	if first:
		return "changed path(s) not merged (%s)" % changes[0]["path"]
	return "%d changed path(s) not merged" % len(changes)


def run(master, dry, now):
	"""Plan under the registry guard, then release claims and notify once per retired job."""
	from smk.agents import registry, results, status_files
	from smk.session import inbox, locking
	ctx = _Context(master)
	if ctx.keep_error or ctx.task_error or ctx.copy_error:
		return [], ["agent completion skipped: " + (ctx.keep_error or ctx.task_error or ctx.copy_error)]
	actions, pending = [], []

	def listing():
		"""Command lines of all processes, one per line."""
		return "\n".join(p.get("cmd") or "" for p in PC.list_processes())
	early = listing()	# read before GUARD; a job is closed only after a second read under GUARD
	with locking.master_guard(master.GUARD, dry):
		from smk.upkeep import archiver
		if not dry and master.master_blocks(for_master(archiver, master._submod)._caller_pid(), locked=True):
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
				p.get("owner") in (job, e.get("agent_id") or job) or status_files.same_status(e, p)
				for p in ctx.procs):
				continue
			if not fresh:	# a process started after the early read must still keep its job
				commands, fresh = listing(), True
				if not commands or active(e, commands):
					continue
			if keep_reason(ctx, job, [e]) or any(
				_copy_reason(ctx, name, copy, copy["path"]) for name, copy in ctx.copies.items()
				if master._job_key(name) == master._job_key(job) and copy.get("path") and os.path.lexists(copy["path"])):
				continue
			if why != "done":
				e.update(archived=timefmt.format_local(now), held=why,
				         held_status=PC.latest_agent_status(status_files.status_abspath(e), decorated=True))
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
