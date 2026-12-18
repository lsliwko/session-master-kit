"""Clean-up of finished agents' work folders and project copies (session-master kit submodule, lazy-loaded by master.py).

A finished agent leaves two kinds of folders behind: its work folder (registry field `work_dir`, inside tooling.agent_cache_dir)
and its project copy (copies registry, inside the copies folder). One function, `decide`, says for a folder whether it may be
removed or is kept and why; `remove_work_dir` does the delete. Three callers use it:
  - agent-done: removes the folders of the agent that just finished (`complete`);
  - the task loop of the master: notices a finished agent once (`loop_step`) and runs the periodic sweep at most once per interval;
  - `master.py sweep-work [--dry-run] [--grace-hours H]`: the same sweep by hand; --dry-run lists every folder with size and reason.

Only folders the kit knows are candidates: an agent registry entry (work folder, or <root>/<agent name>) or a copies registry entry,
inside the configured work root or copies folder. A folder in the work root that no registry knows is listed, never deleted.

A folder is kept when: the agent is not finished (running, orphaned, unknown, archived on request) or its worker is still alive;
its job is on the keep-list (or the keep-list cannot be computed); a linked task is still open; the copy has unmerged changes or an unresolved conflict; the work
folder holds a kept copy; a registered process (not an agent) runs in it; or it was changed after the agent finished and that change
is younger than the grace time.

Config (project config file):
  "work_sweep": {"enabled": true, "interval_hours": 24, "grace_hours": 24}
  enabled=false switches off the removal at agent-done and the periodic sweep (the command still works when called by hand).
Python standard library only."""
import json
import os
import sys
import time
from smk.base import timefmt

M = globals().get("M")	# injected by master._submod()

DEFAULTS = {"enabled": True, "interval_hours": 24.0, "grace_hours": 24.0}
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


def _agents():
	"""Return {name: [registry entries]} of the agent registry (empty when unreadable)."""
	out = {}
	try:
		for e in M.read_procs():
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
		p = M.status_abspath(e.get("status"))
		try:
			if p:
				return os.path.getmtime(p)
		except OSError:
			pass
	return None


class Context:
	"""What `decide` needs, read once per sweep: agents, keep-list, open tasks, registered processes, copies registry, settings."""

	def __init__(self, now=None, grace_hours=None):
		"""Read the registries; a registry that cannot be read is remembered as a reason to keep (never as 'nothing to keep')."""
		self.now = time.time() if now is None else now
		self.cfg = settings()
		if grace_hours is not None:
			self.cfg["grace_hours"] = float(grace_hours)
		self.agents = _agents()
		self.keep, self.keep_error = None, None
		try:
			self.keep = M.keep_jobs()
		except Exception as ex:
			self.keep_error = str(ex) or type(ex).__name__
		self.open_tasks, self.task_error = set(), None
		try:
			self.open_tasks = {M.t_num(e) for e in M.t_load()[1]}
		except Exception as ex:
			self.task_error = str(ex) or type(ex).__name__
		self.procs = []
		try:
			self.procs = [e for e in M.read_procs() if e.get("kind") != "agent" and e.get("pid") is not None and M.proc_alive(e)]
		except Exception:
			pass
		from_copies = M._submod("copies")
		self.copies_mod = from_copies
		try:
			self.copies = from_copies.read_registry()
		except Exception:
			self.copies = {}
		self.kept_copy_paths = []
		self.sizes = {}

	def entries_of(self, job):
		"""Agent registry entries whose name is JOB (a copy job `foo` also belongs to the agent `foo-YYYYMMDD`)."""
		if job in self.agents:
			return self.agents[job]
		key = M._job_key(job)
		return [e for n, es in self.agents.items() if M._job_key(n) == key for e in es]


def _agent_state(e):
	"""Return the agent state for cleanup, keeping a live worker even after its status reports completion."""
	pid, start = e.get("worker_pid"), e.get("worker_lstart")
	if pid and not e.get("worker_exit") and (M.proc_alive(dict(pid=pid, lstart=start)) if start else M.PC.pid_alive(pid) is True):
		return "RUNNING"
	return M.agent_state(e)


def _status_reason(entries):
	"""Return a reason to keep when the last STATUS line of a status file of ENTRIES is not DONE (a hand-off or any other state)."""
	from smk.agents import status_files
	for e in entries:
		line = status_files.PC.latest_agent_status(status_files.status_abspath(e.get("status"))) if e.get("status") else None
		if line and not line.startswith("STATUS: DONE"):
			return "last status is not DONE (%s)" % line[:60]
	return None


def _result_reason(job):
	"""Return a reason to keep when the token ledger holds the latest result of JOB as partial or bad, else None (unreadable = None)."""
	try:
		from smk.agents import registry
		rows = registry.PC.state_files().read_jsonl(registry.LEDGER, registry.PC.state_files().is_object, errors="replace")
		key = M._job_key(job)
		runs = registry.agent_runs([p for _, p, _ in rows if p and M._job_key(str(p.get("agent") or "")) == key])
	except Exception:
		return None
	result = runs[-1].get("result") if runs else None
	return "result %s (job not finished)" % result if result in ("partial", "bad") else None


def _agent_reason(ctx, job, at_done=False):
	"""Return (entries, reason to keep or None) for JOB, considering agent activity before the keep-list and linked tasks."""
	entries = ctx.entries_of(job)
	if not entries:
		return [], "agent unknown (not in the agent registry)"
	if any(e.get("archived") for e in entries):
		return entries, "agent archived (work dir kept on request)"
	states = [_agent_state(e) for e in entries]
	if any(s != "DONE" for s in states):
		return entries, "agent not finished (%s)" % ", ".join(sorted(set(states)))
	why = _status_reason(entries) or (_result_reason(job) if at_done else None)
	if why:
		return entries, why
	if ctx.keep_error is not None:
		return entries, "keep-list cannot be computed (%s)" % ctx.keep_error
	why = M.keep_match(job, ctx.keep)
	if why:
		return entries, "on the keep-list (%s)" % "; ".join(why)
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
	try:
		info = cm.copy_info(job, ctx.copies)
		changes = cm.scan_changes(info)
	except cm.MergeStop as ex:
		return "copy cannot be checked (%s)" % ex
	except Exception as ex:
		return "copy cannot be checked (%s)" % (str(ex) or type(ex).__name__)
	if not changes:
		return None
	merge = entry.get("merge") or {}
	if merge.get("state") in ("conflict", "tests-failed"):
		return "merge has an unresolved conflict or failed tests (%s)" % merge.get("state")
	if merge.get("state") == "applied" and merge.get("sha") == cm.changes_sha(changes):
		return None
	return "%d changed path(s) not merged" % len(changes)


def _shared_reason(ctx, job, path):
	"""Return a reason to keep the work folder PATH of JOB when another registered job (other name) uses the same folder and is kept."""
	rp = os.path.realpath(path)
	for name, es in ctx.agents.items():
		if M._job_key(name) == M._job_key(job):
			continue
		if not any(e.get("work_dir") and os.path.realpath(e["work_dir"]) == rp for e in es):
			continue
		_, why = _agent_reason(ctx, name)
		if why:
			return "shared with job %s (%s)" % (name, why)
	return None


def decide(ctx, kind, job, path, entries=None):
	"""The single decision for one folder. KIND is "work" or "copy". Return (True, "ok to remove: ...") or (False, reason to keep)."""
	if not os.path.lexists(path):
		return False, "already gone"
	if os.path.islink(path):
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
	size, newest = _scan(path)
	ctx.sizes[path] = size
	why = _grace_reason(ctx, entries, newest)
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
		return True, "finished, merged or unchanged, %s" % _mb(size)
	for cp in ctx.kept_copy_paths:
		if _inside(cp, path):
			return False, "holds a kept copy (%s)" % cp
	return True, "finished, not kept, %s" % _mb(size)


def _copies_root_of(ctx, path):
	"""Return the copies folder (default <state>/copies, or the base of config copies.dir) that strictly contains PATH, else None."""
	cm = ctx.copies_mod
	roots = [cm.copies_dir()]
	d = cm._cfg().get("dir")
	if d:
		d = str(d)
		roots.append(cm._abs(d.split("{job}")[0] if "{job}" in d else d))
	return next((r for r in roots if os.path.isdir(r) and _inside(path, r)), None)


def collect(ctx):
	"""Return (items, unknown): items = [{"kind", "job", "path", "ok", "reason", "bytes"}] for every known folder, unknown = folders of the
	work root that no registry knows. Copies are decided first, so a work folder holding a kept copy is kept."""
	items, seen = [], set()
	for job in sorted(ctx.copies):
		path = (ctx.copies[job] or {}).get("path")
		if not path or not os.path.lexists(path):
			continue
		ok, why = decide(ctx, "copy", job, path)
		items.append({"kind": "copy", "job": job, "path": path, "ok": ok, "reason": why})
		seen.add(os.path.realpath(path))
	root = M._work_root()
	work = {}
	for name, entries in ctx.agents.items():
		path = next((e["work_dir"] for e in reversed(entries) if e.get("work_dir")), None) or (os.path.join(root, name) if root else None)
		if path:
			work[name] = path
	for name in sorted(work):
		path = work[name]
		if not os.path.lexists(path):
			continue
		ok, why = decide(ctx, "work", name, path)
		items.append({"kind": "work", "job": name, "path": path, "ok": ok, "reason": why})
		seen.add(os.path.realpath(path))
	unknown = []
	if root and os.path.isdir(root):
		unknown = [os.path.join(root, n) for n in sorted(os.listdir(root)) if os.path.realpath(os.path.join(root, n)) not in seen]
	for it in items:
		it["bytes"] = ctx.sizes.get(it["path"], 0)
	return items, unknown


def _remove_if_finished(job, path, root=None):
	"""Recheck agent and process activity under the registry lock before deleting PATH."""
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		rows = M.read_procs()
		key = M._job_key(job)
		rp = os.path.realpath(path)
		entries = [e for e in rows if e.get("kind") == "agent" and
		           (M._job_key(e.get("agent")) == key or
		            (e.get("work_dir") and (os.path.realpath(e["work_dir"]) == rp or _inside(e["work_dir"], rp))))]
		if not entries or any(_agent_state(e) != "DONE" for e in entries):
			return "work dir kept during recheck (agent state): %s" % path
		procs = [e for e in rows if e.get("kind") != "agent" and e.get("pid") is not None and M.proc_alive(e)]
		why = _process_reason(procs, rp)
		if why:
			return "work dir kept during recheck (%s): %s" % (why, path)
		return M.remove_work_dir(path, root=root, job=job)


def _remove_copy(ctx, item):
	"""Delete a copy folder (and its job folder when that is empty afterwards) and its base data; return the 'removed' line or a reason."""
	cm, path, job = ctx.copies_mod, item["path"], item["job"]
	root = _copies_root_of(ctx, path)
	if root is None:
		return "copy kept (not inside the copies folder): %s" % path
	target = os.path.dirname(path) if os.path.basename(os.path.dirname(path)) == job and _inside(os.path.dirname(path), root) else path
	line = _remove_if_finished(job, target, root=root)
	if line.startswith("work dir removed"):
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


def apply(ctx, items):
	"""Delete eligible items that still pass the activity check. A failed delete keeps the folder for the next sweep.
	Return (removed count, removed bytes, failed count, lines)."""
	n = size = failed = 0
	lines = []
	for it in items:
		if not it["ok"]:
			continue
		try:
			line = _remove_copy(ctx, it) if it["kind"] == "copy" else _remove_if_finished(it["job"], it["path"])
		except Exception as ex:
			failed += 1
			lines.append("delete failed, kept for the next sweep: %s (%s)" % (it["path"], str(ex) or type(ex).__name__))
			continue
		lines.append(line)
		if line.startswith("work dir removed"):
			n, size = n + 1, size + it.get("bytes", 0)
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
	items, unknown = collect(ctx)
	if dry:
		for it in items:
			out("%s %-4s %-40s %9s  %s | %s" % ("REMOVE" if it["ok"] else "KEEP  ", it["kind"], it["job"], _mb(it["bytes"]), it["reason"], it["path"]))
		for p in unknown:
			out("KEEP   dir  %-40s %9s  unknown folder: no registry knows it (never deleted) | %s" % (os.path.basename(p), "", p))
		out("dry run: %d of %d folder(s) would be removed (%s); %d unknown folder(s); nothing deleted" % (
			sum(1 for i in items if i["ok"]), len(items), _mb(sum(i["bytes"] for i in items if i["ok"])), len(unknown)))
		return None
	n, size, failed, lines = apply(ctx, items)
	for l in lines:
		out(l)
	return summary_line(n, size, failed)


def complete(name, out=print):
	"""Called by agent-done: remove the folders of the agent NAME when `decide` allows it; otherwise print why they stay (the sweep
	tries again). Never raises."""
	try:
		cfg = settings()
		st = _read_state()
		st.setdefault("noticed", [])
		if name not in st["noticed"]:
			st["noticed"].append(name)
			st["noticed"] = st["noticed"][-500:]
			_write_state(st)
		if not cfg["enabled"]:
			return
		ctx = Context()
		ctx.at_done = True	# the result of this run counts only now: a later sweep goes by status, tasks and keep-list
		items, _ = collect(ctx)
		mine = [i for i in items if i["job"] == name or M._job_key(i["job"]) == M._job_key(name)]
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
	its interval is over. Return a log line when something was removed (else None). Never raises; a failed delete never stops the loop."""
	try:
		cfg = settings()
		if not cfg["enabled"]:
			return None
		now = time.time() if now is None else now
		st = _read_state()
		noticed = [n for n in st.get("noticed") or [] if isinstance(n, str)]
		agents = _agents()
		fresh = [n for n, es in agents.items() if n not in noticed and all(_agent_state(e) == "DONE" for e in es)]
		due = now - float(st.get("last") or 0) >= cfg["interval_hours"] * 3600
		if not fresh and not due:
			return None
		st["noticed"] = (noticed + fresh)[-500:]
		if due:
			st["last"] = now
		_write_state(st)	# before the work: a crash or a slow sweep is not repeated every round
		ctx = Context(now=now)
		items, _ = collect(ctx)
		if not due:
			items = [i for i in items if any(i["job"] == f or M._job_key(i["job"]) == M._job_key(f) for f in fresh)]
		n, size, failed, lines = apply(ctx, items)
		results = [line if line.startswith("work dir kept (results save failed:") else line.partition("\n")[2] for line in lines]
		return "\n".join(filter(None, [summary_line(n, size, failed), *results])) or None
	except Exception:
		return None


def cli(args, out=print):
	"""`master.py sweep-work [--dry-run] [--grace-hours H]`; return the exit code. A real run is master-only."""
	dry = "--dry-run" in args
	rest = [a for a in args if a != "--dry-run"]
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
	line = run(dry=dry, grace_hours=grace, out=out)
	if line:
		out(line)
	elif not dry:
		out("work sweep: nothing to remove")
	return 0
