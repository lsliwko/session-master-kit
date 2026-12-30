"""Agent and process registration, task inference and agent state."""
import contextlib
import os
import re
import sys

from smk.base.binding import for_master
from smk.ledger import access
from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import status_files, state as execution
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
	owners = {e["id"]: e.get("project_id", "home") for e in access.current(_submod).ledger_events(False)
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
		procs = [e for e in running.read_procs() if e.get("kind") == "agent" or e.get("pid") != pid or not processes.proc_alive(e)]
		procs.append({"project_id": (home.PROJECTS.selected or running.agent_project(owner) or home.PROJECTS.of(processes.proc_cwd(pid) or os.getcwd()) or "home") if home.PROJECTS else "home",
		              "pid": pid, "lstart": row["start"], "owner": owner, "what": what, "cmd": row["cmd"][:200],
		              "log": os.path.abspath(log) if log else None, "status": status, "added": timefmt.format_local(),
		              "detached": PC.parent_gone(row) if detached is None else bool(detached)})
		running.write_procs(procs)
	print(f"registered pid {pid} for {owner}: {what}")
	signals.emit("proc_add", pid=pid, owner=owner, what=what, log=os.path.abspath(log) if log else None, status=status,
	             log_path=os.path.abspath(log) if log else None, status_path=status)


def _same_agent(e, name, status, agent_id=None, *, hook=False):
	"""Match the job name, agent ID or active status file. A late dispatch hook can also match a completed brief by its status file."""
	if e.get("kind") != "agent":
		return False
	if e.get("agent") == name or (agent_id and e.get("agent_id") == agent_id) or (e.get("agent_id") and e.get("agent_id") == name):
		return True
	return bool(status) and (not e.get("done") or (hook and e.get("brief_path"))) and status_files._norm_status(e) == status_files._norm_status(status)


def set_status_path(entry, path, rows):
	"""Correct an unambiguous agent status path in the caller's locked registry snapshot."""
	roots = [os.path.abspath(folder) for _, folder in status_files.status_dirs()]
	full = status_files._norm_status(dict(entry, status=path))
	if (not full or not full.endswith(".md") or os.path.dirname(full) not in roots or not os.path.isfile(full)
	    or any(other is not entry and status_files._norm_status(other) == full for other in rows)):
		return False
	try:
		PC.checked_write_path(full)
	except OSError:
		return False
	entry["status"] = path
	return True


def job_project(tasks, prior, status):
	"""Project key of a job: its TASKS, else its earlier entry PRIOR, else the project that the full path STATUS lies in."""
	return project_for_tasks(tasks, status_files.entry_key(prior) if prior else status_files.path_project(status) if os.path.isabs(status) else None)


def job_status(status, name, key, prior=None):
	"""STATUS as it is registered for job NAME of project KEY. The file that the entry PRIOR already names keeps its registered path, and an
	agent of an added project that is already writing at the home (status-all lists its file) is registered with that file."""
	path = status_files.clean_status_path(status)
	if prior and prior.get("status") and status_files._norm_status(prior, strict=True) == status_files._norm_status(dict(prior, status=path), strict=True):
		return prior["status"]
	here = status_files._norm_status(path)
	if (key != "home" and here and os.path.dirname(here) == os.path.normpath(status_files.status_dir()) and os.path.isfile(here)
	        and not status_files._looks_finished(here) and not os.path.isfile(os.path.join(status_files.status_dir(key), os.path.basename(here)))):
		status, key = PC.posix_path(home.rel_repo_path(here)), "home"
	return status_files.validate_status(status, name, key)


def infer_tasks(name, what=""):
	"""Task numbers an agent serves, read from its job name (`t12-t15-...` prefix; else from the description `T12`), and only those that
	exist in the tasks ledger (all of them when the ledger cannot be read). Returns (numbers, "name" | "description" | None)."""
	m = re.match(r"((?:t\d+(?:-|$))+)", str(name or "").lower())
	src, nums = ("name", re.findall(r"t(\d+)", m.group(1))) if m else ("description", re.findall(r"(?<![0-9A-Za-z])[Tt](\d+)(?![0-9])", str(what or "")))
	nums = [n for n in dict.fromkeys(int(x) for x in nums) if n > 0]
	try:
		known = {int(ev["id"]) for ev in access.current(_submod).ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "add"}
		nums = [n for n in nums if n in known] if known else nums
	except Exception:
		pass
	return (nums, src) if nums else ([], None)


def unknown_tasks(tasks):
	"""Those of TASKS that the tasks ledger does not have; [] when it cannot be read."""
	from smk.ledger import revisions
	try:
		values = revisions.load(LEDGER).values if tasks else {}
	except Exception:
		return []
	return [n for n in tasks or () if "T%d" % n not in values]


def agent_add(owner, name, what, status, agent_id=None, me=None, by=None, quiet=False, tasks=None, work_dir=None, job_kind=None, fresh=False, provider=None, model=None, effort=None, prompt="", brief_path=None, context_limit=None, continues=None, est=None, devices=None, *, run_id=None, worker_pid=None, worker_start=None, status_root=None, reservation=None, reasons=None, require_limit=False, length=None):
	"""tasks (10.2.0): task numbers the agent works on; kept from an earlier entry of the same agent when not given, else read from the
	job name or the description (infer_tasks; entry field tasks_from). job_kind: the brief's kind (agent-done default kind).
	work_dir: absolute path of the agent's work folder (`archive` removes it); kept from an earlier entry when not given.
	brief_path: the original brief's custom path, kept when the agent hook merges into the entry.
	context_limit: an assigned token cap and reason. An empty mapping clears a prior assignment.
	require_limit (`agent-add`): refuse a top or deep MODEL without a limit of its own or of an earlier entry; nothing is written.
	Re-registering a finished job starts a new run and supersedes any final status from its previous run.
	A new reservation also supersedes terminal status left behind after removal of its registry entry.
	fresh: a new agent continues the job; the agent id and the start time of the earlier entry are not kept.
	Return the registered entry, including the run ID assigned under the guard."""
	status = status_files.clean_status_path(status)
	if status is not None and (not isinstance(status, str) or not status.endswith(".md") or any(c in status for c in "\0\r\n")):
		raise KitError("agent status must be a Markdown file path")
	if status:
		from smk.copies import copies
		status_root = status_root or for_master(copies, _submod).copy_path(name) or os.environ.get("AGENT_ROOT")
	caller = processes.session_pid()
	me = me or caller
	if me is None and not quiet:
		print("agent-add: the owning session process could not be detected; the agent has no verified worker yet", file=sys.stderr)
	os.makedirs(os.path.dirname(running.PROCS), exist_ok=True)
	start, inferred = processes.proc_start_time(me), ([], None) if tasks else infer_tasks(name, what)	# before the guard
	with open(master_lock.GUARD, "a+") as g:
		locking.start_retry(locking.lock_ex, g)
		access.current(_submod).ledger_mode()
		if by != "agent-hook":
			access.current(_submod).master_only_write("agent registration", locked=True, me=caller)
		if run_id is not None and PC.state_files().load_json(running.PROCS, list)[0] not in ("missing", "ok"):
			raise KitError("agent-add: cannot verify the process registry")
		old = running.read_procs()
		if status:
			if not status_root:
				# A later observation or the Agent hook may arrive without the launch environment.
				status_root = next((e["status_root"] for e in old if e.get("status_root") and (
					e.get("agent") == name or (by == "agent-hook" and e.get("brief_path")
					and os.path.basename(e["status"]) == name + ".md"))), None)
			prior = next((e for e in old if _same_agent(e, name, status, agent_id, hook=by == "agent-hook")), {})
			prior = dict(prior, tasks=list(tasks)) if tasks and prior else prior	# --task also tells the project of an entry without one
			target = key = job_project(list(tasks or []) or prior.get("tasks") or inferred[0], prior, status)
			copied = status_files.copy_status_path(name, status_root, status, key)
			if not copied and prior.get("status_root") and (copied := status_files.registered_copy_status(status)):
				status_root = prior["status_root"]	# registered in another folder of the copy by an earlier kit
			told = by == "agent-hook" and not prior and not os.path.isabs(status)	# a native agent writes where its brief says: below the home
			status = copied or job_status(status, name, "home" if told else key, prior)
		# a relative path of an earlier run is found in its project
		full = None if not status else status_files._norm_status(dict(prior, status=status) if prior.get("status") else status, strict=True)
		prev = [e for e in old if _same_agent(e, name, full, agent_id, hook=by == "agent-hook")]
		if len(prev) > 1 or (prev and prev[0].get("agent") != name and prev[0].get("agent_id") != name
		                     and not (by == "agent-hook" and prev[0].get("brief_path"))):
			raise KitError("agent-add: ambiguous job or status file")
		procs = [e for e in old if not _same_agent(e, name, full, agent_id, hook=by == "agent-hook")]
		prior_run = prev[0] if len(prev) == 1 else {}
		# A nested Agent call can quote its parent's status path. It cannot replace the registered dispatch.
		if by == "agent-hook" and prior_run and not fresh and (
			(prior_run.get("pid") and prior_run["pid"] != me)
			or (start and not processes.same_start(prior_run.get("lstart"), start))
			or (provider and prior_run.get("provider") and prior_run["provider"] != provider)
			or (agent_id and prior_run.get("agent_id") and prior_run["agent_id"] != agent_id)):
			return prior_run
		if (prior_run.get("status") and (run_id or prior_run.get("external") or prior_run.get("agent_run"))
		    and not fresh and not prior_run.get("done")):
			if full != status_files._norm_status(dict(prior_run, tasks=list(tasks or []) or prior_run.get("tasks")), strict=True):
				raise KitError("agent-add: status file conflicts with registered run")
			status = prior_run["status"]
		if run_id is not None:
			if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", run_id)
			    or (prev and (prior_run.get("agent") != name or prior_run.get("run_id") != run_id
			                 or prior_run.get("owner") != owner or prior_run.get("status") != status
			                 or prior_run.get("archived") or prior_run.get("done") or prior_run.get("agent_run")))
			    or any(e.get("run_id") == run_id for e in procs)):
				raise KitError("agent-add: stale or ambiguous external run")
			if worker_pid is not None or worker_start is not None:
				if (worker_pid in (me, prior_run.get("pid"), prior_run.get("launcher_pid")) or prior_run.get("worker_exit")
				    or (prior_run.get("worker_pid") and (worker_pid, worker_start) != (prior_run["worker_pid"], prior_run.get("worker_lstart")))
				    or any(e.get("worker_pid") == worker_pid and e.get("worker_lstart") == worker_start
				           and not (e.get("worker_exit") or e.get("done")) for e in procs)
				    or processes.identity_state(worker_pid, worker_start) != "alive"):
					raise KitError("agent-add: worker identity unconfirmed or changed")
		elif worker_pid is not None or worker_start is not None:
			raise KitError("agent-add: worker identity requires a run ID")
		if by == "agent-hook" and prev and prev[0].get("brief_path"):
			name = prev[0]["agent"]
		entry = {"kind": "agent", "agent": name, "pid": me, "lstart": start, "owner": owner, "what": what,
		         "status": status, "added": timefmt.format_local()}
		base = status_files.status_base(status, prior_run)
		if base:
			entry["status_base"] = base
		if status:
			if copied:
				entry["status_root"] = os.path.abspath(status_root)
			if by == "agent-hook" or brief_path:
				folders = map(os.path.abspath, status_files.report_folders(key if os.path.isabs(status) else "home"))
				if (not copied and os.path.dirname(full) not in folders) or (by == "agent-hook" and prior_run.get("status")):
					status_files.registered_status(full, prior_run)
			PC.checked_write_path(full)
		observing = by == "agent-hook" and prev and not fresh and (
			not agent_id or not prior_run.get("agent_id") or agent_id == prior_run["agent_id"])
		final = bool(prev and status_files.status_final(full, decorated=True))
		restarting = bool(prev and not observing and (prior_run.get("done") or final))
		if run_id is not None and restarting:
			raise KitError("agent-add: cannot reopen a finished run with an observation")
		if fresh or restarting:
			for role in ("launcher", "worker"):
				pid = prior_run.get(role + "_pid")
				if pid and not (role == "worker" and prior_run.get("worker_exit")):
					if processes.identity_state(pid, prior_run.get(role + "_lstart")) != "dead":
						raise KitError(f"agent-add: cannot confirm previous {role} stopped")
		aid = agent_id or (prior_run.get("agent_id") if not fresh and not restarting else None)
		if aid:
			entry["agent_id"] = aid
		if reservation and prev and not restarting and prior_run.get("run_id") != reservation:
			raise KitError("brief: a different run already registered this job")
		entry["run_id"] = run_id or reservation or (prev[0].get("run_id") if prev and not fresh and not restarting else None) or os.urandom(12).hex()
		if prev and not fresh and not restarting:
			entry["added"] = prev[0].get("added", entry["added"])
			# A task link updates the same run. Keep the launch evidence used by model resolution and liveness checks.
			for key in ("manual_devices", "agent_run", "launcher_pid", "launcher_lstart", "worker_pid", "worker_lstart", "worker_exit",
			            "worker_rc", "worker_seconds", "worker_tokens", "pending_history", "first_request", "external", "detached", "mail_run", "log", "followup_from", "followups", "requested_model", "observed_model", "launch_effort", "observed_effort"):
				if key in prev[0]:
					entry[key] = prev[0][key]
			if entry.get("external") or entry.get("agent_run") or run_id:
				for key in ("owner", "pid", "lstart", "by", "model_id"):
					if key in prior_run:
						entry[key] = prior_run[key]
		if run_id:
			entry["external"] = True
			if worker_pid is not None:
				entry.update(worker_pid=worker_pid, worker_lstart=worker_start)
			if model:
				entry["observed_model"] = model
			if effort:
				entry["observed_effort"] = effort
		if devices:
			entry["manual_devices"] = list(dict.fromkeys(entry.get("manual_devices", []) + list(devices)))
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
		entry["project_id"] = project_for_tasks(tl, status_files.entry_key(prev[0]) if prev else target if status else None)
		if prior_run.get("run_id") == entry["run_id"] and status_files.entry_key(prior_run) == entry["project_id"]:
			entry["project_id"] = prior_run.get("project_id", "home")	# the ledger has the run under the key that the entry was recorded with
		if run_id and access.current(_submod).ledger_mode():	# refused before the row is saved: the ledger would refuse it afterwards
			from smk.ledger import revisions
			held = revisions.load(LEDGER, fresh=True).values.get("R:" + run_id) or {}
			if held.get("agent", name) != name or held.get("project_id", entry["project_id"]) != entry["project_id"]:
				raise KitError(f"agent-add: run ID {run_id} belongs to another job")
		if entry.get("external") and prev and (entry["project_id"] != prior_run.get("project_id", "home")
		                                       or name != prior_run.get("agent") or status != prior_run.get("status")):
			raise KitError("agent-add: external run belongs to a different job or project")
		jk = job_kind or next((p["job_kind"] for p in prev if p.get("job_kind")), None)
		if jk:
			entry["job_kind"] = jk
		job_size = length or next((p["length"] for p in prev if p.get("length")), None)
		if job_size:
			entry["length"] = job_size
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
		if require_limit and not context_limit and model:
			need, need_tier, _ = P.requires_context_limit(provider or "claude", model, P.saved_settings(home.STATE, home.CONFIG), home.CONFIG)
			if need:
				raise KitError("agent-add: " + P.context_limit_missing(provider or "claude", model, need_tier))
		if context_limit:
			entry["context_limit"] = context_limit
		from smk.usage import agent_metadata
		source = for_master(agent_metadata, _submod).Sources()
		provider, model, jk = source.resolve({}, entry, prompt=prompt, use_transcript=False)
		for key, value in (("provider", provider), ("brief_model", model), ("job_kind", jk)):
			if value:
				entry[key] = value
		if observing and (final or prior_run.get("done")):
			entry = dict(prior_run, **entry)
		if entry.get("external") and entry == prior_run:
			return entry
		procs.append(entry)
		if final and not observing:
			status_files._append_agent_restart(full, dict(prior_run, tasks=tl))
		# A post-dispatch Agent hook may already be observing the current worker's report.
		elif by != "agent-hook" and (not prev or fresh) and (
			status_files.status_final(full, decorated=True) or status_files.status_handoff(full, decorated=True)
		):
			status_files._append_agent_restart(full, dict(entry, status=full))
		if entry.get("external") and entry.get("worker_pid") and run_id:
			from smk.agents import external
			external.commit(procs, prior_run, entry)
		else:
			running.write_procs(procs)
		if not entry.get("done") and not reservation:
			# Safe to repeat: a start that the text ledger already holds adds nothing.
			locking.start_retry(observe_run, entry, procs, est=est, reasons=reasons, caller=caller)
	if not quiet:
		worker = f", worker pid {worker_pid}" if worker_pid is not None else ""
		print(f"registered agent {name} of {entry['owner']} (session pid {entry['pid']}{worker}): {what}" + (f" (replaced {len(prev)} earlier entry)" if prev else "")
		      + (" (tasks %s)" % ",".join("T%d" % n for n in tl) if tl else ""))
	payload = dict(agent=name, owner=entry["owner"], what=what, status=status, agent_id=entry.get("agent_id"), replaced=len(prev), status_path=status)
	if entry.get("external"):
		payload["run_id"] = entry["run_id"]
	if tl:
		payload["tasks"] = tl	# 10.2.0, only when linked (payload of unlinked agents unchanged)
		if est:
			payload["est"] = est	# estimate for linked tasks that have none
	signals.emit("agent_add", **payload)
	return entry


def unstarted_run(entry):
	"""The run ID of a registration under which nothing was started yet, else None: the start that follows takes it over,
	so that one start has one run record."""
	if entry and not any(entry.get(k) for k in ("agent_run", "external", "done", "worker_pid")) and entry.get("by") != "agent-hook":
		return entry.get("run_id")
	return None


def agent_device(job, name):
	"""Append one manual device to the current run, or clear its manual tags with None."""
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		rows = running.read_procs()
		entry = next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("agent") == job and not e.get("archived")), None)
		if not entry or entry.get("done"):
			raise KitError(f"agent-device: no open agent named {job}")
		if name is None:
			entry.pop("manual_devices", None)
		elif name not in entry.setdefault("manual_devices", []):
			entry["manual_devices"].append(name)
		running.write_procs(rows)
	print(f"{job} manual devices: " + (", ".join(entry.get("manual_devices", [])) or "none"))


def _ledger_file():
	"""Resolve the project ledger before the master facade is necessarily bound."""
	from smk.ledger import host, places
	with host.read_scope(REPO=home.REPO, TOOLING=home.TOOLING):
		return places.ledger_path()


LEDGER = _ledger_file()


def task_categories(tasks):
	"""The category of each of TASKS in the tasks ledger, None for one without (never raises)."""
	try:
		ledger = access.current(_submod)
		facts = ledger.task_facts(ledger.ledger_events(False))
		return [facts.get(n, {}).get("category") for n in tasks]
	except Exception:
		return [None] * len(tasks)


def task_category(tasks):
	"""Category of the first of TASKS that has one in the tasks ledger, else None (never raises)."""
	return next(filter(None, task_categories(tasks)), None)


def agent_runs(rows=None):
	"""Project completed runs for reporting, including any later measurements or verdicts."""
	from smk.ledger import records, revisions
	state = revisions.load(LEDGER) if rows is None else revisions.replay(rows)
	return [row for _, row in records.run_rows(state)]


def observe_run(entry, entries, *, ended=False, est=None, reasons=None, caller=None):
	"""Record only public facts from a registration or a verified launcher receipt."""
	row = dict(project_id=entry.get("project_id", "home"), provider=entry.get("provider"),
	           model=entry.get("observed_model") or entry.get("requested_model") or entry.get("brief_model"),
	           kind=entry.get("job_kind"), effort=entry.get("launch_effort") or entry.get("brief_effort"))
	if ended:
		seconds = entry.get("worker_seconds")
		row.update(tokens=entry.get("worker_tokens"), seconds=round(seconds) if seconds is not None else None)
	saved = {}
	token_ledger_append(entry["agent"], row, entry.get("tasks"), run_id=entry["run_id"], guarded=True,
	                    entry=dict(entry, est=est, reasons=reasons), entries=entries, start=not ended, charge=ended,
	                    launcher=bool(entry.get("agent_run")), saved=saved, caller=caller)
	return saved


def token_ledger_append(name, row, tasks=None, dedupe=True, *, run_id=None, guarded=False, entry=None,
                        entries=None, start=False, charge=False, size=None, saved=None, launcher=False, caller=None):
	"""Apply a single run command under the registry and ledger locks, returning its previous result."""
	ledger = access.current(_submod)
	from smk.ledger import host, records, revisions, store
	project = (row or {}).get("project_id") or running.agent_project(name) or project_for_tasks(tasks)
	run_id = run_id or (row or {}).get("run_id")
	if run_id and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", run_id):
		raise KitError("Invalid run ID")
	if not ledger.ledger_mode():
		raise KitError("Run records need the ledger. Run master.py ledger-import first.")

	def update():
		"""Publish run metadata, usage and associated changes under the ledger lock."""
		if prepared and revisions.load(LEDGER) is prepared[0]:
			state, projected = revisions._private(prepared[0]), prepared[2]
		else:	# not prepared, or another writer was first
			state, projected = revisions.load(LEDGER, fresh=True), None
		ref = "R:" + run_id if run_id else None
		if not ref and dedupe:
			ref = next((k for k, r in reversed(list(records.run_rows(state))) if r.get("agent") == name
			            and r.get("project_id", "home") == project), None)
		ref = ref or "R:" + os.urandom(12).hex()
		run = dict(state.values.get(ref, {}))
		if run.get("agent", name) != name or run.get("project_id", project) != project:
			raise KitError(f"Conflicting run owner for {ref}")
		usage_key = ref + "/usage"
		usage = dict(state.values.get(usage_key, {"charged": False}))
		old = dict(run, **{k: usage[k] for k in ("tokens", "seconds") if k in usage}) if "time" in run else None
		if row is None and (not tasks or not old):
			return old
		store.kit_checkout_guard(LEDGER)
		data = row or {}
		run.update(agent=name, project_id=project)
		if ref not in state.values or run_id:
			run["run_id"] = ref[2:]
		if start and old:
			raise KitError(f"Run {ref} already finished")
		if not start:
			run.setdefault("time", data.get("time") or timefmt.format_local(offset=True))
		if tasks or data.get("tasks"):
			if not old or not run.get("tasks"):
				run["tasks"] = list(tasks or data["tasks"])
		from smk.usage import agent_metadata
		known = for_master(agent_metadata, _submod).known
		for key in ("provider", "model", "model_id", "kind", "effort", "result", "rework", "note", "handover", "verdict"):
			target = "agent_kind" if key == "kind" else key
			if data.get(key) is not None and (not old or key in ("result", "rework", "note", "handover", "verdict") or not known(run.get(target))):
				run[target] = data[key]
		if charge and run.get("tasks") and not old:
			missing = [n for n in run["tasks"] if f"T{n}" not in state.values]
			if missing:
				print("WARNING: no such task %s: its share is not recorded" % ", ".join("T%d" % n for n in missing), file=sys.stderr)
				run["tasks"] = [n for n in run["tasks"] if n not in missing]
		put = {} if run == state.values.get(ref) else {ref: run}
		stamp = dict(ts=store.ts_now(), kit=home.kit_version())
		fence = master_lock.current_fence_token()
		if fence:
			stamp["fence"] = fence
		actor = (master_lock.read_lock() or {}).get("name") or "master"
		if launcher:
			actor = ref
		elif not start or not entry or entry.get("by") != "agent-hook":
			store.master_only_write("run results", locked=True, me=caller)
		for field in ("tokens", "seconds"):
			if data.get(field) is not None and usage.get(field) is None:
				usage[field] = data[field]
				if usage.get("charged", True):
					usage["unallocated"] = [*usage.get("unallocated", ()), field]
		if charge and run.get("tasks"):
			records.stage_charges(state, run, usage, put, size, saved, dict(stamp, session=actor), projected)
		if any(k in usage for k in ("tokens", "seconds")) and usage != state.values.get(usage_key):
			put[usage_key] = usage
		if start and entry and entry.get("reasons"):
			# Model justifications belong to the same revision as their registration.
			changes = [dict(reason, **stamp, session=actor, project_id=project) for reason in entry["reasons"]]
			put.update(records.command(state, changes, staged=True)["put"])
		if entry and run.get("tasks"):
			plugin = host.progress_plugin()
			if callable(getattr(plugin, "run_changes", None)):
				plugin.run_changes(state, dict(entry, tasks=run["tasks"]), put, ended=not start, entries=entries)
		if put:
			revisions.publish(LEDGER, by=actor, project=project, op="start" if start else "measure" if old else "finish",
			                  put=put, base=state, **stamp)
		return old

	prepared = None
	if charge and not store._LEDGER_LOCK_HELD[0] and LEDGER == ledger.ledger_path():
		try:
			prepared = store.shared_facts()	# read before the lock; nobody may change it
		except Exception:
			pass	# the read under the lock reports the problem
	os.makedirs(os.path.dirname(master_lock.GUARD), exist_ok=True)
	with (contextlib.nullcontext() if guarded else open(master_lock.GUARD, "a+")) as g:
		if g is not None:
			locking.lock_ex(g)
		return store._with_ledger_lock(update)


def active_agent(e, state=None):
	"""Count only verified execution, including a worker waiting for a resource."""
	return e.get("kind") == "agent" and not e.get("archived") and (state or agent_state(e)) in execution.LIVE


def foreground_launcher_alive(e):
	"""A foreground job is owned by its launcher until dispatch and receipts finish."""
	pid, start = e.get("launcher_pid"), e.get("launcher_lstart")
	return bool(pid and (processes.proc_alive(dict(pid=pid, lstart=start)) if start else PC.pid_alive(pid) is True))


def agent_state(e, status_line=None):
	"""Project the shared observation onto the legacy state string."""
	return execution.resolve(e, home.REPO, home.STATE, line=status_line, probe=processes.owner_state, locate=status_files.status_abspath)["state"]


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
