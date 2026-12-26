"""Clean-up of finished agents' work folders and project copies (session-master kit submodule, lazy-loaded by master.py).

A finished agent leaves two kinds of folders behind: its work folder (registry field `work_dir`, inside tooling.agent_cache_dir)
and its project copy (copies registry, inside the copies folder). One function, `decide`, says for a folder whether it may be
removed or is kept and why; `remove_work_dir` does the delete. Three callers use it:
  - agent-done: removes the folders of the agent that just finished (`complete`);
  - the task loop of the master: notices a finished agent once (`loop_step`) and runs the periodic sweep at most once per interval;
  - `master.py sweep-work [--dry-run] [--grace-hours H]`: the same sweep by hand; --dry-run lists every folder with size and reason.

Only folders the kit knows are candidates: an agent registry entry (work folder, or <root>/<agent name>) or a copies registry entry,
inside the configured work root or copies folder. A folder in the work root that no registry knows is listed, never deleted.
A removal renames the folder under the registry lock and deletes it after the lock is released; the periodic sweep deletes a
renamed folder (`.smk-removing-<pid>-...`) whose process ended before it could.

A folder is kept when: the agent is not finished (running, orphaned, unknown, archived on request) or its worker is still alive;
its job is on the keep-list (or the keep-list cannot be computed); a linked task is still open; the copy has unmerged changes or an unresolved conflict; the work
folder holds a kept copy; a registered process (not an agent) runs in it; or it was changed after the agent finished and that change
is younger than the grace time.

Config (project config file):
  "work_sweep": {"enabled": true, "interval_hours": 24, "grace_hours": 24, "per_round": 25}
  per_round is the most folders one round of the task loop removes; the others wait for the next round.
  enabled=false switches off the removal at agent-done and the periodic sweep (the command still works when called by hand).
Python standard library only."""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from smk.base import timefmt
from smk.agents import workdirs
from smk.base.errors import KitError
from smk.upkeep import agent_completion, artifacts

M = globals().get("M")	# injected by master._submod()

DEFAULTS = {"enabled": True, "interval_hours": 24.0, "grace_hours": 24.0, "per_round": 25}
WALK_LIMIT = 300000	# entries scanned per folder for size and newest change
TOLERANCE_S = 300	# changes up to this long after the end of the agent belong to its final writes


def settings():
	"""Return the "work_sweep" config block with defaults (a missing or invalid value falls back to its default)."""
	raw = M.CONFIG.get("work_sweep")
	raw = raw if isinstance(raw, dict) else {}
	out = dict(DEFAULTS)
	if isinstance(raw.get("enabled"), bool):
		out["enabled"] = raw["enabled"]
	for key in ("interval_hours", "grace_hours"):
		val = raw.get(key)
		if isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val < float("inf") and (key == "grace_hours" or val > 0):
			out[key] = float(val)
	val = raw.get("per_round")
	if type(val) is int and val > 0:
		out["per_round"] = val
	return out


def _state_path():
	"""Return the path of the sweep state file (last sweep time, agents already noticed)."""
	return os.path.join(M.STATE, "work-sweep.json")


def _read_state():
	"""Return the sweep state dict (empty when missing or unreadable)."""
	try:
		with open(_state_path(), encoding="utf-8") as f:
			d = json.load(f)
		return d if isinstance(d, dict) else {}
	except (OSError, ValueError):
		return {}


def _write_state(d):
	"""Write the sweep state; never raises."""
	try:
		os.makedirs(M.STATE, exist_ok=True)
		M._write_state_json(_state_path(), d)
	except Exception:
		pass


def _epoch(text):
	"""Registry records require local time to the second."""
	return timefmt.parse_local(str(text)[:19], "%Y-%m-%d %H:%M:%S")


def _inside(path, root):
	"""Return True when the real path PATH lies strictly inside the real folder ROOT."""
	rp, rr = os.path.realpath(path), os.path.realpath(root)
	return rp != rr and rp.startswith(rr.rstrip(os.sep) + os.sep)


def _scan(path):
	"""Return (bytes, newest change epoch) of the files under PATH (symlinks are not followed, not counted)."""
	size, newest, n = 0, 0.0, 0
	for dp, dn, fn in os.walk(path):
		for name in fn + dn:
			n += 1
			try:
				st = os.lstat(os.path.join(dp, name))
			except OSError:
				continue
			newest = max(newest, st.st_mtime)
			if name in fn:
				size += st.st_size
			if n >= WALK_LIMIT:
				return size, newest
	return size, newest


def _mb(nbytes):
	"""Return NBYTES as 'X.X MB'."""
	return "%.1f MB" % (nbytes / 1048576.0)


def _agents(rows=None):
	"""Return {name: [registry entries]} of the agent registry (empty when unreadable)."""
	out = {}
	try:
		for e in M.read_procs() if rows is None else rows:
			if e.get("kind") == "agent" and e.get("agent"):
				out.setdefault(e["agent"], []).append(e)
	except Exception:
		pass
	return out


def _ended(entries):
	"""Return the latest end time (epoch) of the agent's entries, else the mtime of its status file, else None."""
	times = [t for t in (_epoch(e.get("ended")) for e in entries) if t is not None]
	if times:
		return max(times)
	for e in entries:
		p = M.status_abspath(e)
		try:
			if p:
				return os.path.getmtime(p)
		except OSError:
			pass
	return None


class Context:
	"""What `decide` needs, read once per sweep: agents, keep-list, open tasks, registered processes, copies registry, settings."""

	def __init__(self, now=None, grace_hours=None, *, guarded_rows=None):
		"""Read the registries; a registry that cannot be read is remembered as a reason to keep (never as 'nothing to keep')."""
		self.now = time.time() if now is None else now
		self.cfg = settings()
		if grace_hours is not None:
			self.cfg["grace_hours"] = float(grace_hours)
		self.agents = _agents(guarded_rows)
		self.keep, self.keep_error = None, None
		try:
			self.keep = M.keep_jobs(known_jobs=self.agents, strict=True)
			for job in agent_completion.policy(M.CONFIG).get("keep", []):
				self.keep.setdefault(job, []).append("maintenance.agents.keep")
		except Exception as ex:
			self.keep_error = str(ex) or type(ex).__name__
		self.open_tasks, self.closed_tasks, self.task_error = set(), set(), None
		try:
			_, opened, closed = M.t_load()
			self.open_tasks = {M.t_num(e) for e in opened}
			self.closed_tasks = {M.t_num(e) for e in closed}
		except Exception as ex:
			self.task_error = str(ex) or type(ex).__name__
		self.procs = []
		if guarded_rows is None:  # _remove_if_finished checks live processes immediately before removal.
			try:
				with M.proc_table_snapshot():
					self.procs = [e for e in M.read_procs() if e.get("kind") != "agent" and e.get("pid") is not None and M.proc_alive(e)]
			except Exception:
				pass
		from_copies = M._submod("copies")
		self.copies_mod = from_copies
		state, copies, error = M.PC.state_files().load_json(from_copies.registry_path(), dict)
		self.copy_error = None if state in ("ok", "missing") else error or state
		self.copies = copies or {}
		self.audit = artifacts.Audit(M, self.copies)
		self.kept_copy_paths = []
		self.sizes = {}
		self.grace_first = False	# True: walk every candidate for the grace time before the other folder checks

	def entries_of(self, job):
		"""Agent registry entries whose name is JOB (a copy job `foo` also belongs to the agent `foo-YYYYMMDD`)."""
		if job in self.agents:
			return self.agents[job]
		key = M._job_key(job)
		return [e for n, es in self.agents.items() if M._job_key(n) == key for e in es]


def _agent_state(e):
	"""Return the agent state for cleanup, keeping a live worker even after its status reports completion."""
	pid, start = e.get("worker_pid"), e.get("worker_lstart")
	if pid and not e.get("worker_exit") and M.owner_state(dict(pid=pid, lstart=start)) != "dead":
		return "RUNNING"
	if e.get("held") and e.get("archived"):
		return "DONE"  # release still requires the task and successor checks
	if e.get("worker_rc") and (not e.get("done") or e.get("done_by") == "status file"):
		return "FAILED"
	return M.agent_state(e)


def _status_reason(entries):
	"""Return a reason to keep when the last STATUS line of a status file of ENTRIES is not DONE (a hand-off or any other state)."""
	from smk.agents import status_files
	for e in entries:
		if e.get("held"):
			continue
		line = status_files.PC.latest_agent_status(status_files.status_abspath(e), decorated=True) if e.get("status") else None
		if line and not re.match(r"STATUS: DONE\b", line):
			return "last status is not DONE (%s)" % line[:60]
		if e.get("status_root"):
			try:
				if status_files.collect_status(e["agent"], e["status_root"], e["status"], key=status_files.entry_key(e), dry=True):
					return "status not copied to project"
			except (OSError, KitError) as ex:
				return "status left in the copy (%s)" % ex
	return None


def _result_reason(job):
	"""Return a reason to keep when the token ledger holds the latest result of JOB as partial or bad, else None (unreadable = None)."""
	try:
		from smk.agents import registry
		key = M._job_key(job)
		runs = [p for p in registry.agent_runs() if M._job_key(str(p.get("agent") or "")) == key]
	except Exception:
		return None
	if runs and runs[-1].get("handover") and not runs[-1].get("verdict"):
		return "handed over (job not finished)"
	result = runs[-1].get("result") if runs else None
	return "result %s (job not finished)" % result if result in ("partial", "bad") else None


def keep_reason(ctx, job, entries):
	"""Respect both the registry name and any differently named status file."""
	if ctx.keep_error is not None:
		return "keep-list cannot be computed (%s)" % ctx.keep_error
	names = {job} | {os.path.splitext(os.path.basename(e["status"]))[0] for e in entries if e.get("status")}
	why = [r for name in sorted(names) for r in M.keep_match(name, ctx.keep)]
	if why:
		return "on the keep-list (%s)" % "; ".join(why)


def _reference_reason(ctx, e, seen):
	"""Keep every predecessor until all branches of its explicit handoff chain finish."""
	job = e["agent"]
	if job in seen:
		return "cyclic handoff"
	children = agent_completion.successors(e, _continuing(ctx))
	if e.get("held"):
		if M.PC.latest_agent_status(M.status_abspath(e), decorated=True) != e.get("held_status"):
			return "held status changed"
		tasks = e.get("tasks") or []
		if (not tasks and not children) or not ctx.closed_tasks.issuperset(tasks):
			return "held for review"
		if not hasattr(ctx, "commands"):
			ctx.commands = "\n".join(row.get("cmd") or "" for row in M.PC.list_processes())
		if not ctx.commands or agent_completion.active(e, ctx.commands):
			return "held for a live process"
	for child in children:
		if child.get("released") and child.get("archived"):
			continue
		if (_agent_state(child) != "DONE" or (child.get("archived") and not child.get("held"))
		    or _status_reason([child]) or keep_reason(ctx, child["agent"], [child])
		    or ctx.open_tasks.intersection(child.get("tasks") or []) or _reference_reason(ctx, child, seen | {job})):
			return "held for successor " + child["agent"]


def _agent_reason(ctx, job, at_done=False):
	"""Return (entries, reason to keep or None) for JOB, considering agent activity before the keep-list and linked tasks."""
	entries = ctx.entries_of(job)
	if not entries:
		return [], "agent unknown (not in the agent registry)"
	if any(e.get("archived") and not e.get("held") for e in entries):
		return entries, "agent archived (work dir kept on request)"
	states = [_agent_state(e) for e in entries]
	if any(s != "DONE" for s in states):
		return entries, "agent not finished (%s)" % ", ".join(sorted(set(states)))
	why = _status_reason(entries) or (_result_reason(job) if at_done else None)
	if why:
		return entries, why
	if ctx.copy_error:
		return entries, "copies registry cannot be read"
	why = keep_reason(ctx, job, entries)
	if why:
		return entries, why
	for e in entries:
		why = _reference_reason(ctx, e, set())
		if why:
			return entries, why
	if ctx.task_error is not None:
		return entries, "tasks cannot be read (%s)" % ctx.task_error
	tasks = sorted({t for e in entries for t in (e.get("tasks") or []) if t in ctx.open_tasks})
	if tasks:
		return entries, "linked task still open (%s)" % ", ".join("T%d" % t for t in tasks)
	return entries, None


def _grace_reason(ctx, entries, newest):
	"""Return a reason to keep when the folder changed after the agent finished and that change is younger than the grace time."""
	ended = _ended(entries)
	if not newest or ctx.now - newest >= ctx.cfg["grace_hours"] * 3600:
		return None
	if ended is not None and newest <= ended + TOLERANCE_S:
		return None
	return "changed %d min ago, after the agent finished (grace %g h)" % ((ctx.now - newest) / 60, ctx.cfg["grace_hours"])


def _process_reason(procs, path):
	"""Return a reason to keep when a registered process works in PATH (its log or, where the OS tells, its working folder)."""
	rp = os.path.realpath(path)
	for e in procs:
		log = e.get("log")
		if log and (os.path.realpath(log) + os.sep).startswith(rp.rstrip(os.sep) + os.sep):
			return "process %s (pid %s) logs into it" % (e.get("what", "?")[:40], e.get("pid"))
		try:
			cwd = M.PC.proc_cwd(e["pid"])
		except Exception:
			cwd = None
		if cwd and (os.path.realpath(cwd) + os.sep).startswith(rp.rstrip(os.sep) + os.sep):
			return "process %s (pid %s) runs in it" % (e.get("what", "?")[:40], e.get("pid"))
	return None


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


def _real(ctx, path):
	"""Return the real path of PATH, resolved once per sweep context."""
	memo = ctx.__dict__.setdefault("real_paths", {})
	if path not in memo:
		memo[path] = os.path.realpath(path)
	return memo[path]


def _continuing(ctx):
	"""The agent entries that continue another one (only these can be a successor), listed once per sweep context."""
	memo = ctx.__dict__
	if "continuing" not in memo:
		memo["continuing"] = [e for es in ctx.agents.values() for e in es if e.get("continues")]
	return memo["continuing"]


def _jobs_in(ctx, path):
	"""The names of the agents, in registry order, that have the folder PATH as their work folder."""
	memo = ctx.__dict__
	if "by_dir" not in memo:
		memo["by_dir"] = {}
		for name, es in ctx.agents.items():
			for rp in {_real(ctx, e["work_dir"]) for e in es if e.get("work_dir")}:
				memo["by_dir"].setdefault(rp, []).append(name)
	return memo["by_dir"].get(_real(ctx, path), [])


def _shared_reason(ctx, job, path):
	"""Return a reason to keep the work folder PATH of JOB when another registered job (other name) uses the same folder and is kept."""
	for name in _jobs_in(ctx, path):
		if M._job_key(name) == M._job_key(job):
			continue
		_, why = _agent_reason(ctx, name)
		if why:
			return "shared with job %s (%s)" % (name, why)
	return None


def decide(ctx, kind, job, path, entries=None):
	"""The single decision for one folder. KIND is "work" or "copy". Return (True, "ok to remove: ...") or (False, reason to keep)."""
	if not os.path.lexists(path):
		return False, "already gone"
	if os.path.islink(path) or os.path.realpath(path) != os.path.abspath(path):
		return False, "is a symlink"
	entries = ctx.entries_of(job) if entries is None else entries
	_, why = _agent_reason(ctx, job, getattr(ctx, "at_done", False))
	if why:
		return False, why
	if kind == "work":
		why = _shared_reason(ctx, job, path)
		if why:
			return False, why
	if kind == "copy":
		root = _copies_root_of(ctx, path)
		if root is None:
			return False, "not inside the copies folder"
	else:
		root = M._work_root()
		if not root:
			return False, "no work root configured"
		if not _inside(path, root):
			return False, "not strictly inside the work root"
	# The walk for the grace time and the size reads the whole folder: it is last, so that a folder kept for another reason is not walked.
	if ctx.grace_first:
		why = _walk_reason(ctx, entries, path)
		if why:
			return False, why
	why = _process_reason(ctx.procs, path)
	if why:
		return False, why
	if kind == "copy":
		why = _copy_reason(ctx, job, ctx.copies.get(job) or {}, path)
		if why:
			ctx.kept_copy_paths.append(path)
			return False, why
	else:
		for cp in ctx.kept_copy_paths:
			if _inside(cp, path):
				return False, "holds a kept copy (%s)" % cp
		why = ctx.audit.protect(path)
		if why:
			return False, why
	if not ctx.grace_first:
		why = _walk_reason(ctx, entries, path)
		if why:
			return False, why
	return True, "finished, %s, %s" % ("merged or unchanged" if kind == "copy" else "not kept", _mb(ctx.sizes[path]))


def _walk_reason(ctx, entries, path):
	"""Walk PATH: remember its size and return the grace time reason to keep, or None."""
	ctx.sizes[path], newest = _scan(path)
	return _grace_reason(ctx, entries, newest)


def _copies_roots(ctx):
	"""Return the copies folders: default <state>/copies, and the base of config copies.dir when set."""
	cm = ctx.copies_mod
	roots = [cm.copies_dir()]
	d = cm._cfg().get("dir")
	if d:
		d = str(d)
		roots.append(cm._abs(d.split("{job}")[0] if "{job}" in d else d))
	return roots


def _copies_root_of(ctx, path):
	"""Return the copies folder (default <state>/copies, or the base of config copies.dir) that strictly contains PATH, else None."""
	return next((r for r in _copies_roots(ctx) if os.path.isdir(r) and _inside(path, r)), None)


def collect(ctx, job_keys=None, on_item=None):
	"""Return (items, unknown) for all folders or the selected job keys. Only a full sweep lists unknown folders.
	Decide copies before work folders and retain the full registries for protection checks. ON_ITEM is called with each item as soon as
	it is decided."""
	with M.proc_table_snapshot():	# one `ps` for all worker checks; every removal checks its folder again
		return _collect(ctx, job_keys, on_item)


def _collect(ctx, job_keys, on_item):
	"""The body of `collect`."""
	items, seen = [], set()

	def add(kind, job, path):
		"""Decide one folder."""
		ok, why = decide(ctx, kind, job, path)
		items.append({"kind": kind, "job": job, "path": path, "ok": ok, "reason": why, "bytes": ctx.sizes.get(path)})
		seen.add(os.path.realpath(path))
		if on_item:
			on_item(items[-1])

	for job in sorted(ctx.copies):
		if job_keys is not None and M._job_key(job) not in job_keys:
			continue
		path = (ctx.copies[job] or {}).get("path")
		if not path or not os.path.lexists(path):
			continue
		add("copy", job, path)
	root = M._work_root()
	work = {}
	for name, entries in ctx.agents.items():
		if job_keys is not None and M._job_key(name) not in job_keys:
			continue
		path = next((e["work_dir"] for e in reversed(entries) if e.get("work_dir")), None) or (os.path.join(root, name) if root else None)
		if path:
			work[name] = path
	for name in sorted(work):
		path = work[name]
		if not os.path.lexists(path):
			continue
		add("work", name, path)
	unknown = []
	if job_keys is None and root and os.path.isdir(root):
		unknown = [os.path.join(root, n) for n in sorted(os.listdir(root)) if os.path.realpath(os.path.join(root, n)) not in seen]
	return items, unknown


def _related(rows, job, path):
	"""The agent entries of JOB and those whose work folder is PATH or lies inside it."""
	key = M._job_key(job)
	rp = os.path.realpath(path)
	return [e for e in rows if e.get("kind") == "agent" and
	        (M._job_key(e.get("agent")) == key or
	         (e.get("work_dir") and (os.path.realpath(e["work_dir"]) == rp or _inside(e["work_dir"], rp))))]


def _live_reason(rows, copies, path, root):
	"""A reason to keep PATH because a registered process works in it or, for a work folder, because a copy lies in it."""
	rp = os.path.realpath(path)
	with M.proc_table_snapshot():
		procs = [e for e in rows if e.get("kind") != "agent" and e.get("pid") is not None and M.proc_alive(e)]
	why = _process_reason(procs, rp)
	if why:
		return why
	if root is None and any(c.get("path") and os.path.lexists(c["path"]) and
	                        (_inside(c["path"], path) or os.path.realpath(c["path"]) == rp) for c in copies.values()):
		return "nested copy"
	return None


def _remove_if_finished(job, path, root=None):
	"""Recheck PATH, then delete it. The full recheck and the saving of results run without the registry lock; under the lock only what
	can have changed since is compared before the folder is renamed. The delete runs after the lock is released."""
	rows = M.read_procs()
	key = M._job_key(job)
	entries = _related(rows, job, path)
	current = Context(guarded_rows=rows)
	if root is not None:
		owned = (current.copies.get(job) or {}).get("path") == path
	else:
		owned = any(M._job_key(e.get("agent")) == key and
		            (e.get("work_dir") or os.path.join(M._work_root() or "", e["agent"])) == path for e in entries)
	if not owned or not entries or any(_agent_reason(current, e["agent"])[1] for e in entries):
		return "work dir kept during recheck (agent state): %s" % path
	why = _live_reason(rows, current.copies, path, root)
	if not why and root is None:
		why = current.audit.protect(path)
	if why:
		return "work dir kept during recheck (%s): %s" % (why, path)

	@contextmanager
	def guard():
		"""Hold the registry lock for the rename; yield the refusal line when something changed, else None."""
		with open(M.GUARD, "a+") as lock:
			M.lock_ex(lock)
			latest = M.read_procs()
			now = _related(latest, job, path)
			copies = M.PC.state_files().load_json(current.copies_mod.registry_path(), dict)[1] or {}
			with M.proc_table_snapshot():
				same = now == entries and all(_agent_state(e) == "DONE" for e in now)
			if root is not None:
				same = same and (copies.get(job) or {}).get("path") == path
			why = _live_reason(latest, copies, path, root) if same else "agent state"
			yield "work dir kept during recheck (%s): %s" % (why, path) if why else None
			if why or os.path.lexists(path):
				return
			changed = False
			for e in now:
				if e.get("held") and not M._submod("archiver")._has_folder(e, copies):
					del e["held"]
					e.pop("held_status", None)
					e["released"] = timefmt.format_local()
					changed = True
			if changed:
				M.write_procs(latest)

	with workdirs.deferred_removal():
		return M.remove_work_dir(path, root=root, job=job, guard=guard)


def _remove_copy(ctx, item):
	"""Delete a copy folder (and its job folder when that is empty afterwards) and its base data; return the 'removed' line or a reason."""
	cm, path, job = ctx.copies_mod, item["path"], item["job"]
	root = _copies_root_of(ctx, path)
	if root is None:
		return "copy kept (not inside the copies folder): %s" % path
	line = _remove_if_finished(job, path, root=root)
	if line.startswith("work dir removed"):
		parent = os.path.dirname(path)
		if os.path.basename(parent) == job and _inside(parent, root) and not any(e.get("work_dir") == parent for e in ctx.entries_of(job)):
			try:
				os.rmdir(parent)  # never recursively delete unexamined siblings
			except OSError:
				pass
		for p in cm.base_files(job):
			try:
				os.remove(p)
			except OSError:
				pass
		try:
			cm.update_registry(job, {"swept": cm._now()})
		except Exception:
			pass
	return line


def apply(ctx, items, limit=None):
	"""Delete eligible items that still pass the activity check, at most LIMIT of them. A failed delete keeps the folder for the next
	sweep. Return (removed count, removed bytes, failed count, lines)."""
	n = size = failed = 0
	lines = []
	for it in [i for i in items if i["ok"]][:limit]:
		try:
			line = _remove_copy(ctx, it) if it["kind"] == "copy" else _remove_if_finished(it["job"], it["path"])
		except Exception as ex:
			failed += 1
			lines.append("delete failed, kept for the next sweep: %s (%s)" % (it["path"], str(ex) or type(ex).__name__))
			continue
		lines.append(line)
		if line.startswith("work dir removed"):
			n, size = n + 1, size + (it.get("bytes") or 0)
		elif not line.startswith(("work dir already gone", "work dir kept during recheck")):
			failed += 1
	return n, size, failed, lines


def summary_line(n, size, failed):
	"""Return the one-line log text of a sweep that removed something, else None."""
	if not n:
		return None
	return "work sweep: removed %d folder(s), %s%s" % (n, _mb(size), "; %d delete(s) failed, retried next sweep" % failed if failed else "")


def run(dry=False, grace_hours=None, out=print):
	"""The sweep over all known folders. Dry: print every folder with size and reason, delete nothing. Return the log line or None."""
	ctx = Context(grace_hours=grace_hours)

	def show(it):
		"""Print one decided folder at once; a folder that was not walked has no size."""
		size = "-" if it["bytes"] is None else _mb(it["bytes"])
		out("%s %-4s %-40s %9s  %s | %s" % ("REMOVE" if it["ok"] else "KEEP  ", it["kind"], it["job"], size, it["reason"], it["path"]))
		sys.stdout.flush()

	items, unknown = collect(ctx, on_item=show if dry else None)
	if dry:
		for p in unknown:
			out("KEEP   dir  %-40s %9s  unknown folder: no registry knows it (never deleted) | %s" % (os.path.basename(p), "", p))
		out("dry run: %d of %d folder(s) would be removed (%s); %d unknown folder(s); nothing deleted" % (
			sum(1 for i in items if i["ok"]), len(items), _mb(sum(i["bytes"] or 0 for i in items if i["ok"])), len(unknown)))
		return None
	n, size, failed, lines = apply(ctx, items)
	for l in lines:
		out(l)
	return summary_line(n, size, failed)


def _notices(st, agents):
	"""Keep notices for registered runs only. Older state recorded just the job names."""
	runs = {name: sorted(str(e.get("run_id") or e.get("added") or "") for e in entries)
	        for name, entries in agents.items()}
	saved = st.get("noticed", {})
	if isinstance(saved, list):
		saved = {n: runs[n] for n in saved if isinstance(n, str) and n in runs
		         and all(_agent_state(e) == "DONE" for e in agents[n])}
	if not isinstance(saved, dict):
		saved = {}
	noticed = {n: ids for n, ids in runs.items() if saved.get(n) == ids}
	return runs, noticed


def _queue(st):
	"""The job keys that wait for a later round."""
	queue = st.get("queue")
	return [k for k in queue if isinstance(k, str)] if isinstance(queue, list) else []


def pending():
	"""True when an earlier round left folders to remove."""
	return bool(_queue(_read_state()))


def complete(name, out=print):
	"""Called by agent-done: remove the folders of the agent NAME when `decide` allows it; otherwise print why they stay (the sweep
	tries again). Never raises."""
	try:
		cfg = settings()
		ctx = Context() if cfg["enabled"] else None
		st = _read_state()
		runs, noticed = _notices(st, ctx.agents if ctx is not None else _agents())
		if name in runs and name not in noticed:
			noticed[name] = runs[name]
			st["noticed"] = noticed
			_write_state(st)
		if ctx is None:
			return
		ctx.at_done = True	# the result of this run counts only now: a later sweep goes by status, tasks and keep-list
		mine, _ = collect(ctx, job_keys={M._job_key(name)})
		mine.sort(key=lambda i: i["kind"] == "work")	# the decision on the work folder is the last line
		for it in mine:
			if it["ok"]:
				line = apply(ctx, [it])[3][0]
				head, _, saved = line.partition("\n")
				for l in ([saved] if saved else []) + [head]:
					out(l)
			else:
				out("%s kept: %s (%s)" % ("work dir" if it["kind"] == "work" else "copy", it["path"], it["reason"]))
	except Exception as ex:
		out("work sweep at completion skipped: %s" % (str(ex) or type(ex).__name__))


def loop_step(now=None):
	"""One round of the master's task loop: try the folders of agents seen finished for the first time, then run the periodic sweep when
	its interval is over. One round removes at most `per_round` folders, the jobs of the others wait in the state file. Return a log line
	when something was removed (else None). Never raises; a failed delete never stops the loop."""
	try:
		cfg = settings()
		if not cfg["enabled"]:
			return None
		now = time.time() if now is None else now
		st = _read_state()
		agents = _agents()
		runs, noticed = _notices(st, agents)
		fresh = {n: runs[n] for n, es in agents.items() if n not in noticed and all(_agent_state(e) == "DONE" for e in es)}
		due = now - float(st.get("last") or 0) >= cfg["interval_hours"] * 3600
		queue = [] if due else _queue(st)	# a due sweep decides everything again
		if not fresh and not due and not queue:
			if agents and isinstance(st.get("noticed"), list):
				st["noticed"] = noticed
				_write_state(st)
			return None
		noticed.update(fresh)
		st["noticed"] = noticed
		if due:
			st["last"] = now
		_write_state(st)	# before the work: a crash or a slow sweep is not repeated every round
		ctx = Context(now=now)
		if due:	# folders renamed for deletion by a process that ended before deleting them
			workdirs.purge_removals([M._work_root(), *_copies_roots(ctx)])
		per_round = cfg["per_round"]
		keys = None if due else {M._job_key(name) for name in fresh} | set(queue[:per_round])
		items, _ = collect(ctx, job_keys=keys)
		left = [M._job_key(i["job"]) for i in items if i["ok"]][per_round:]
		st = _read_state()
		st["queue"] = list(dict.fromkeys(left + queue[per_round:]))
		_write_state(st)
		n, size, failed, lines = apply(ctx, items, limit=per_round)
		results = [line if line.startswith("work dir kept (results save failed:") else line.partition("\n")[2] for line in lines]
		return "\n".join(filter(None, [summary_line(n, size, failed), *results])) or None
	except Exception:
		return None


def _special(mode, dry, grace, out):
	"""Run one explicit, mutually exclusive maintenance operation. Never fall through to full cleanup."""
	with ExitStack() as locks:
		if not dry:
			guard = locks.enter_context(open(M.GUARD, "a+"))
			M.lock_ex(guard)
			if M.master_blocks(M.session_pid(), locked=True):
				return 1
		ctx = Context(grace_hours=grace)
		# --disposable acts on "unarchived artifact": that reason must only name a folder that is past the grace time.
		ctx.grace_first = mode == "--disposable"
		if ctx.copy_error:
			raise ValueError("unreadable copies registry")
		items, _ = collect(ctx)
		roots = []
		disposable = ctx.audit.cfg.get("disposable", [])
		if mode == "--disposable" and (not isinstance(disposable, list) or any(
			not isinstance(d, str) or not all(p.lower() != ".git" and M._submod("job_results")._component(p)
			                                  for p in d.split("/")) for d in disposable)):
			raise ValueError("work_sweep.disposable must list literal relative directory paths")
		for item in items:
			path, job = Path(item["path"]), item["job"]
			copy = item["kind"] == "copy"
			if not path.is_dir() or path.resolve() != path or any(p == path or path in p.parents for p in
			                                                  (Path.home().resolve(), Path(M.PROJECT).resolve(), Path(M.STATE).resolve())):
				continue
			if mode == "--audit":
				if not copy and M._work_root() and _inside(path, M._work_root()):
					for name, match in ctx.audit.scan(path):
						out(f"MATCH {job}/{name} = {match}" if match else f"UNARCHIVED {job}/{name}")
				continue
			if not item["ok"] and not (mode == "--disposable" and item["reason"].startswith("unarchived artifact:")):
				continue
			if any(e.get("held") for e in ctx.entries_of(job)) or any(
				e.get("work_dir") and _inside(e["work_dir"], path) for rows in ctx.agents.values() for e in rows):
				continue
			if not copy and any(c == path or c in path.parents for c in ctx.audit.excluded):
				continue
			if mode == "--dedupe":
				if copy and not dry:
					locks.enter_context(ctx.copies_mod._copy_lock(job, wait=0))
				roots.append((path, ctx.audit.excluded))
			elif not copy:
				for name in disposable:
					target = path / name
					if not target.is_dir() or target.resolve() != target or not _inside(target, path):
						continue
					if any(c == target or c in target.parents or target in c.parents for c in ctx.audit.excluded):
						continue
					if any(os.path.ismount(p) for p in (target, *target.parents) if _inside(p, path)):
						continue
					if (path / "RESULTS").exists() or any(not match for _, match in ctx.audit.scan(target)):
						continue
					if not dry:
						shutil.rmtree(target)
					out(("would remove " if dry else "removed ") + str(target))
		if mode == "--dedupe":
			artifacts.dedupe(roots, dry, out)
	return 0


def cli(args, out=print):
	"""`master.py sweep-work [--dry-run] [--grace-hours H]`; return the exit code. A real run is master-only."""
	mode = next((a for a in args if a in ("--audit", "--dedupe", "--disposable")), None)
	dry = "--dry-run" in args or mode == "--audit"
	rest = [a for a in args if a not in ("--dry-run", mode)]
	grace = None
	if "--grace-hours" in rest:
		i = rest.index("--grace-hours")
		try:
			grace = float(rest[i + 1])
			if grace < 0:
				raise ValueError
		except (IndexError, ValueError):
			sys.stderr.write("usage: master.py sweep-work [--dry-run] [--grace-hours H]\n")
			return 2
		del rest[i:i + 2]
	if rest:
		sys.stderr.write("usage: master.py sweep-work [--dry-run] [--grace-hours H]\n")
		return 2
	if not dry:
		owner = M.master_blocks(M.session_pid())
		if owner:
			out("BLOCKED (master lock): sweep-work is master-only. Master is %s." % owner)
			return 1
	if mode:
		try:
			return _special(mode, dry, grace, out)
		except (OSError, ValueError, M._submod("copies").MergeStop) as exc:
			out("sweep-work: " + str(exc))
			return 1
	line = run(dry=dry, grace_hours=grace, out=out)
	if line:
		out(line)
	elif not dry:
		out("work sweep: nothing to remove")
	return 0
