"""Agent and process registration, task inference and agent state."""
import os
import re
import sys

from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import status_files
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def project_for_tasks(tasks, fallback=None):
	"""Resolve one registered target for an agent, rejecting conflicting task assignments."""
	if not home.PROJECTS:
		return "home"
	ids = set(tasks or ())
	owners = {e["id"]: e.get("project_id", "home") for e in _submod("ledger").ledger_events(False)
	          if e.get("kind") == "t" and e.get("id") in ids} if ids else {}
	keys = set(owners.values())
	if home.PROJECTS.selected:
		keys.add(home.PROJECTS.selected)
	if len(keys) > 1:
		raise KitError("agent tasks must belong to one project")
	key = next(iter(keys), fallback or home.PROJECTS.current())
	if key not in home.PROJECTS.rows:
		raise KitError("unknown project: " + key)
	return key


def proc_add(owner, pid, what, log=None, status=None, detached=None):
	"""Register a running process (PID) with its owner, description, log and status file in the registry."""
	row = processes.proc_row(pid)	# one lookup, before the guard
	if not row:
		raise KitError(f"pid {pid} is not running")
	os.makedirs(os.path.dirname(running.PROCS), exist_ok=True)
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = [e for e in running.read_procs() if e["pid"] != pid or not processes.proc_alive(e)]
		procs.append({"project_id": (home.PROJECTS.selected or running.agent_project(owner) or home.PROJECTS.of(processes.proc_cwd(pid) or os.getcwd()) or "home") if home.PROJECTS else "home",
		              "pid": pid, "lstart": row["start"], "owner": owner, "what": what, "cmd": row["cmd"][:200],
		              "log": os.path.abspath(log) if log else None, "status": status, "added": timefmt.format_local(),
		              "detached": PC.parent_gone(row) if detached is None else bool(detached)})
		running.write_procs(procs)
	print(f"registered pid {pid} for {owner}: {what}")
	signals.emit("proc_add", pid=pid, owner=owner, what=what, log=os.path.abspath(log) if log else None, status=status,
	             log_path=os.path.abspath(log) if log else None, status_path=status)


def _same_agent(e, name, status, agent_id=None):
	"""Registry entry that is this agent: same name, same agent id, or (not done) same status file. Keeps agent-add idempotent when the
	Agent-tool hook registered it first."""
	if e.get("kind") != "agent":
		return False
	if e.get("agent") == name or (agent_id and e.get("agent_id") == agent_id) or (e.get("agent_id") and e.get("agent_id") == name):
		return True
	return bool(status) and not e.get("done") and status_files._norm_status(e.get("status")) == status_files._norm_status(status)


def set_status_path(entry, path, rows):
	"""Correct an unambiguous agent status path in the caller's locked registry snapshot."""
	root = os.path.abspath(os.path.join(home.REPO, home.TOOLING.get("status_dir", "docs/agent-status")))
	full = status_files._norm_status(path)
	if (not full or not full.endswith(".md") or os.path.dirname(full) != root or not os.path.isfile(full)
	    or os.path.realpath(full) != full or any(other is not entry and status_files._norm_status(other.get("status")) == full
	                                            for other in rows)):
		return False
	entry["status"] = path
	return True


def infer_tasks(name, what=""):
	"""Task numbers an agent serves, read from its job name (`t12-t15-...` prefix; else from the description `T12`), and only those that
	exist in the tasks ledger (all of them when the ledger cannot be read). Returns (numbers, "name" | "description" | None)."""
	m = re.match(r"((?:t\d+(?:-|$))+)", str(name or "").lower())
	src, nums = ("name", re.findall(r"t(\d+)", m.group(1))) if m else ("description", re.findall(r"(?<![0-9A-Za-z])[Tt](\d+)(?![0-9])", str(what or "")))
	nums = [n for n in dict.fromkeys(int(x) for x in nums) if n > 0]
	try:
		known = {int(ev["id"]) for ev in _submod("ledger").ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "add"}
		nums = [n for n in nums if n in known] if known else nums
	except Exception:
		pass
	return (nums, src) if nums else ([], None)


def agent_add(owner, name, what, status, agent_id=None, me=None, by=None, quiet=False, tasks=None, work_dir=None, job_kind=None, fresh=False, provider=None, model=None, effort=None, prompt="", brief_path=None, context_limit=None, continues=None, est=None):
	"""tasks (10.2.0): task numbers the agent works on; kept from an earlier entry of the same agent when not given, else read from the
	job name or the description (infer_tasks; entry field tasks_from). job_kind: the brief's kind (agent-done default kind).
	work_dir: absolute path of the agent's work folder (`archive` removes it); kept from an earlier entry when not given.
	brief_path: the original brief's custom path, kept when the agent hook merges into the entry.
	context_limit: an assigned token cap and reason. An empty mapping clears a prior assignment.
	Re-registering a finished job starts a new run and supersedes any final status from its previous run.
	fresh: a new agent continues the job; the agent id and the start time of the earlier entry are not kept."""
	status = status_files.clean_status_path(status)
	me = me or processes.session_pid()
	if me is None and not quiet:
		print("agent-add: the owning session process could not be detected; the agent stays RUNNING until its status file ends with STATUS", file=sys.stderr)
	os.makedirs(os.path.dirname(running.PROCS), exist_ok=True)
	start, inferred = processes.proc_start_time(me), ([], None) if tasks else infer_tasks(name, what)	# before the guard
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		old = running.read_procs()
		prev = [e for e in old if _same_agent(e, name, status, agent_id)]
		procs = [e for e in old if not _same_agent(e, name, status, agent_id)]
		if by == "agent-hook" and prev and prev[0].get("brief_path"):
			name = prev[0]["agent"]
		entry = {"kind": "agent", "agent": name, "pid": me, "lstart": start, "owner": owner, "what": what,
		         "status": status, "added": timefmt.format_local()}
		final = bool(prev and status_files.status_final(status, decorated=True))
		restarting = bool(prev and (prev[0].get("done") or final))
		aid = agent_id or next((p.get("agent_id") for p in prev if p.get("agent_id") and not fresh), None)
		if aid:
			entry["agent_id"] = aid
		entry["run_id"] = (prev[0].get("run_id") if prev and not fresh and not restarting else None) or os.urandom(12).hex()
		if prev and not fresh and not restarting:
			entry["added"] = prev[0].get("added", entry["added"])
			# A task link updates the same run. Keep the launch evidence used by model resolution and liveness checks.
			for key in ("agent_run", "launcher_pid", "launcher_lstart", "worker_pid", "worker_lstart", "worker_exit",
			            "log", "followup_from", "requested_model", "observed_model", "launch_effort", "observed_effort"):
				if key in prev[0]:
					entry[key] = prev[0][key]
		for key, value in (("provider", provider), ("brief_model", model)):
			value = value or (prev[0].get(key) if prev and not fresh else None)
			if value:
				entry[key] = value
		if effort is None and prev and not fresh:
			effort = prev[0].get("brief_effort")
		if effort is not None:
			entry["brief_effort"] = effort
		if by:
			entry["by"] = by
		tl = list(tasks or []) or next((list(p["tasks"]) for p in prev if p.get("tasks")), [])
		if not tl:
			tl, src = inferred
			if tl:
				entry["tasks_from"] = src
		if tl:
			entry["tasks"] = tl
		entry["project_id"] = project_for_tasks(tl, prev[0].get("project_id") if prev else None)
		jk = job_kind or next((p["job_kind"] for p in prev if p.get("job_kind")), None)
		if jk:
			entry["job_kind"] = jk
		wd = work_dir or next((p["work_dir"] for p in prev if p.get("work_dir")), None)
		if wd:
			entry["work_dir"] = wd
		bp = brief_path or next((p["brief_path"] for p in prev if p.get("brief_path")), None)
		if bp:
			entry["brief_path"] = bp
		prior = continues if continues is not None else next((p["continues"] for p in prev if p.get("continues")), [])
		if prior:
			entry["continues"] = prior
		if context_limit is None:
			context_limit = P.brief_context_limit(prompt) or (prev[0].get("context_limit") if prev and not fresh else None)
		if context_limit:
			entry["context_limit"] = context_limit
		source = _submod("agent_metadata").Sources()
		provider, model, jk = source.resolve({}, entry, prompt=prompt, use_transcript=False)
		for key, value in (("provider", provider), ("brief_model", model), ("job_kind", jk)):
			if value:
				entry[key] = value
		procs.append(entry)
		if final:
			status_files._append_agent_restart(status_files.status_abspath(status))
		running.write_procs(procs)
	if not quiet:
		print(f"registered agent {name} of {owner} (session pid {me}): {what}" + (f" (replaced {len(prev)} earlier entry)" if prev else "")
		      + (" (tasks %s)" % ",".join("T%d" % n for n in tl) if tl else ""))
	payload = dict(agent=name, owner=owner, what=what, status=status, agent_id=entry.get("agent_id"), replaced=len(prev), status_path=status)
	if tl:
		payload["tasks"] = tl	# 10.2.0, only when linked (payload of unlinked agents unchanged)
		if est:
			payload["est"] = est	# estimate for linked tasks that have none
	signals.emit("agent_add", **payload)


LEDGER = os.path.join(os.path.dirname(running.PROCS), "token-ledger.jsonl")	# one line per finished agent


def task_category(tasks):
	"""Category of the first of TASKS that has one in the tasks ledger, else None (never raises)."""
	try:
		ledger = _submod("ledger")
		facts = ledger.task_facts(ledger.ledger_events(False))
		return next((facts[n]["category"] for n in tasks if facts.get(n, {}).get("category")), None)
	except Exception:
		return None


def agent_runs(rows):
	"""Apply late verdicts to the preceding run of the same job without counting another run."""
	runs, last = [], {}
	for row in rows:
		name = (row.get("project_id", "home"), str(row.get("agent") or ""))
		if row.get("event") == "verdict":
			if name in last and isinstance(row.get("feedback"), dict):
				last[name].update(row["feedback"])
		else:
			runs.append(row)
			last[name] = row
	return runs


def token_ledger_append(name, row, tasks=None, dedupe=True):
	"""Append the token-ledger ROW of agent NAME under the registry lock. When the ledger already holds tokens of NAME nothing is
	appended: that row is returned (and gets TASKS when it had none), else None. ROW None only looks the row up (and links it).
	DEDUPE false (a job registered again = a new run): the row is always appended."""
	sf = PC.state_files()
	os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		rows = sf.read_jsonl(LEDGER, sf.is_object, errors="replace")
		run_id = (row or {}).get("run_id")
		key = (row or {}).get("project_id") or running.agent_project(name) or project_for_tasks(tasks)
		old = next((p for _, p, _ in reversed(rows) if p and p.get("agent") == name and p.get("event") != "verdict"
		            and p.get("project_id", "home") == key
		            and (dedupe or (run_id and run_id == p.get("run_id")))), None)
		if old is None:
			if row is not None:
				sf.append_jsonl(LEDGER, [row])
		elif tasks and not old.get("tasks"):
			old["tasks"] = list(tasks)
			sf.rewrite_jsonl(LEDGER, [p if p is not None else raw for _, p, raw in rows])
		if old and row:
			current = agent_runs([dict(p) for _, p, _ in rows if p and p.get("agent") == name and p.get("project_id", "home") == key])[-1]
			known = _submod("agent_metadata").known
			feedback = {k: row[k] for k in ("result", "rework", "note") if k in row}
			for key in ("provider", "model", "model_id", "kind"):
				if known(row.get(key)) and not known(current.get(key)):
					feedback[key] = row[key]
			if "tokens" not in current and "tokens" in row:
				feedback["tokens"] = row["tokens"]
			if any(current.get(k) != v for k, v in feedback.items()):
				sf.append_jsonl(LEDGER, [dict(time=row["time"], project_id=old.get("project_id", "home"), agent=name, event="verdict", feedback=feedback)])
		return old



def active_agent(e, state=None):
	"""The dashboard and message writer must agree even when a paused worker's owner is still alive."""
	foreground = bool(e.get("launcher_pid") and not e.get("worker_exit"))
	status = status_files.status_last(e.get("status"))
	return (e.get("kind") == "agent" and not e.get("archived") and not e.get("idle") and
	        not ("launcher_pid" in e and not foreground) and
	        (state or agent_state(e)) == "RUNNING" and
	        str(e.get("state") or "running").upper() in ("RUNNING", "ACTIVE", "WORKING", "IN_PROGRESS") and
	        not re.match(r"^STATUS:\s*(IDLE|PAUSED|BLOCKED|WAITING|STOPPED|CANCELLED|ARCHIVED)\b", status, re.I) and
	        (foreground or not status_files.STATUS_FINAL.match(status.upper())))


def foreground_launcher_alive(e):
	"""A foreground job is owned by its launcher until dispatch and receipts finish."""
	pid, start = e.get("launcher_pid"), e.get("launcher_lstart")
	return bool(pid and (processes.proc_alive(dict(pid=pid, lstart=start)) if start else PC.pid_alive(pid) is True))


def agent_state(e, status_line=None):
	"""RUNNING (owner session alive, not done), DONE, HANDOFF (stopped at its context limit, a successor continues the job), or ORPHANED
	(owner session gone before done)."""
	if foreground_launcher_alive(e):
		return "RUNNING"
	if e.get("done") or (status_files.status_final(e.get("status")) if status_line is None else status_files.STATUS_FINAL.match(status_line)):
		return "DONE"
	if (status_files.status_handoff(e.get("status")) if status_line is None else re.match(r"STATUS: HANDOFF\b", status_line)):
		return "HANDOFF"
	if e.get("worker_exit"):
		return "DONE"
	if e.get("pid") is None:	# registered without a session pid (unsupported host): only the status file can end it
		return "RUNNING"
	return "RUNNING" if processes.proc_alive(e) else "ORPHANED"


def tail(path, n=2):
	"""Last N lines of a file (each cut to 140 characters); reads only the last 16 KB, so huge logs are cheap."""
	try:
		with open(path, "rb") as f:
			f.seek(0, 2)
			f.seek(max(0, f.tell() - 16384))
			lines = f.read().decode("utf-8", "replace").splitlines()
		return [l.rstrip()[:140] for l in lines[-n:]]
	except Exception:
		return []


def unassigned_tag(e):
	"""' [unassigned]' for a registered agent without a task link (`master.py agent-add ... --task N` or a later `agent-done AGENT --task N`), else ''."""
	return "" if e.get("tasks") else " [unassigned]"


def _linked_tasks_closed(tasks, closed):
	"""Whether there is at least one linked task and every linked task is closed."""
	return bool(tasks) and closed.issuperset(tasks)


def find_agent_id(resp):
	"""Agent id from the Agent tool's response (shape not documented: search dict keys, then the text)."""
	if isinstance(resp, dict):
		for k in ("agentId", "agent_id", "agentID", "taskId", "task_id", "name"):
			v = resp.get(k)
			if isinstance(v, str) and v.strip():
				return v.strip()
		for v in resp.values():
			if isinstance(v, (dict, list)):
				r = find_agent_id(v)
				if r:
					return r
	elif isinstance(resp, list):
		for v in resp:
			r = find_agent_id(v)
			if r:
				return r
	elif isinstance(resp, str):
		m = re.search(r"agent[ _-]?id[\"'\s:=]+([\w-]{4,})", resp, re.I)
		if m:
			return m.group(1)
	return None
