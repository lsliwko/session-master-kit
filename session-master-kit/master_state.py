"""Process/agent registry, inbox, file locks and master election of master.py; run inside its namespace by master._include."""
PROCS = os.path.join(STATE, "procs.json")


_STATE_UNREADABLE = set()	# 10.8.1: state files whose last read failed with an OS error (not missing, not corrupt): never overwritten
_STATE_BACKED_UP = set()


def _state_corrupt(path, why, empty):
	"""10.8.1: a corrupt state file is copied to PATH.corrupt-<ts> once (with a warning) before a writer can replace it."""
	if path not in _STATE_BACKED_UP:
		_STATE_BACKED_UP.add(path)
		try:
			PC.state_files().backup_damaged(path, why)
		except OSError:
			pass
	return empty


def _read_state_json(path, kind):
	"""Read a JSON state file of type KIND (list/dict): missing -> empty; corrupt -> backup + empty; OS error -> empty + write refused."""
	status, data, why = PC.state_files().load_json(path, kind)
	if status == "unreadable":
		_STATE_UNREADABLE.add(path)
		return kind()
	_STATE_UNREADABLE.discard(path)
	if status == "damaged":
		return _state_corrupt(path, why, kind())
	return data if status == "ok" else kind()


def _write_state_json(path, data):
	"""Atomically write a state file; raise OSError instead when its previous content could not be read (to avoid overwriting it)."""
	if path in _STATE_UNREADABLE:
		raise OSError("%s could not be read; not overwriting it (retry)" % path)
	PC.state_files().write_json(path, data, indent=1, ensure_ascii=False)


def project_for_tasks(tasks, fallback=None):
	"""Resolve one registered target for an agent, rejecting conflicting task assignments."""
	if not PROJECTS:
		return "home"
	ids = set(tasks or ())
	owners = {e["id"]: e.get("project_id", "home") for e in _submod("ledger").ledger_events(False)
	          if e.get("kind") == "t" and e.get("id") in ids} if ids else {}
	keys = set(owners.values())
	if PROJECTS.selected:
		keys.add(PROJECTS.selected)
	if len(keys) > 1:
		sys.exit("agent tasks must belong to one project")
	key = next(iter(keys), fallback or PROJECTS.current())
	if key not in PROJECTS.rows:
		sys.exit("unknown project: " + key)
	return key


def agent_project(name):
	"""Look up a registered sender by job or host id, including completed runs."""
	if PROJECTS:
		return next((e.get("project_id", "home") for e in reversed(read_procs())
		             if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))), None)


def read_procs():
	"""Return the process registry as a list (empty when missing or corrupt)."""
	rows = _read_state_json(PROCS, list)
	if PROJECTS:
		for row in rows:
			row.setdefault("project_id", "home")
	return rows


def write_procs(procs):
	"""Atomically write the process registry."""
	_write_state_json(PROCS, procs)	# 10.8.1: fsync + replace_retry; refused after a failed read


def proc_alive(e):
	"""Return True when the registry entry `e` still refers to its process: the PID runs and has the recorded start time."""
	# same PID AND same start time (PIDs are reused); 10.8.1: start times compared TZ/locale-independently
	if not alive(e["pid"]):
		return False
	cur, st = proc_start_time(e["pid"]), e.get("lstart")
	return cur == st or (bool(st) and same_start(st, cur))


def proc_add(owner, pid, what, log=None, status=None, detached=None):
	"""Register a running process (PID) with its owner, description, log and status file in the registry."""
	row = proc_row(pid)	# one lookup, before the guard
	if not row:
		sys.exit(f"pid {pid} is not running")
	os.makedirs(os.path.dirname(PROCS), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = [e for e in read_procs() if e["pid"] != pid or not proc_alive(e)]
		procs.append({"project_id": (PROJECTS.selected or agent_project(owner) or PROJECTS.of(proc_cwd(pid) or os.getcwd()) or "home") if PROJECTS else "home",
		              "pid": pid, "lstart": row["start"], "owner": owner, "what": what, "cmd": row["cmd"][:200],
		              "log": os.path.abspath(log) if log else None, "status": status, "added": time.strftime("%Y-%m-%d %H:%M:%S"),
		              "detached": PC.parent_gone(row) if detached is None else bool(detached)})
		write_procs(procs)
	print(f"registered pid {pid} for {owner}: {what}")
	plugin_event("proc_add", pid=pid, owner=owner, what=what, log=os.path.abspath(log) if log else None, status=status,
	             log_path=os.path.abspath(log) if log else None, status_path=status)


def _same_agent(e, name, status, agent_id=None):
	"""Registry entry that is this agent: same name, same agent id, or (not done) same status file. Keeps agent-add idempotent when the
	Agent-tool hook registered it first."""
	if e.get("kind") != "agent":
		return False
	if e.get("agent") == name or (agent_id and e.get("agent_id") == agent_id) or (e.get("agent_id") and e.get("agent_id") == name):
		return True
	return bool(status) and not e.get("done") and _norm_status(e.get("status")) == _norm_status(status)


def _norm_status(p):
	"""Absolute normalised path of a status file (relative paths are taken from the project)."""
	if not p:
		return None
	return os.path.normpath(p if os.path.isabs(p) else os.path.join(REPO, p))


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
	me = me or session_pid()
	if me is None and not quiet:
		print("agent-add: the owning session process could not be detected; the agent stays RUNNING until its status file ends with STATUS", file=sys.stderr)
	os.makedirs(os.path.dirname(PROCS), exist_ok=True)
	start, inferred = proc_start_time(me), ([], None) if tasks else infer_tasks(name, what)	# before the guard
	with open(GUARD, "a+") as g:
		lock_ex(g)
		old = read_procs()
		prev = [e for e in old if _same_agent(e, name, status, agent_id)]
		procs = [e for e in old if not _same_agent(e, name, status, agent_id)]
		if by == "agent-hook" and prev and prev[0].get("brief_path"):
			name = prev[0]["agent"]
		entry = {"kind": "agent", "agent": name, "pid": me, "lstart": start, "owner": owner, "what": what,
		         "status": status, "added": time.strftime("%Y-%m-%d %H:%M:%S")}
		final = bool(prev and status_final(status, decorated=True))
		restarting = bool(prev and (prev[0].get("done") or final))
		aid = agent_id or next((p.get("agent_id") for p in prev if p.get("agent_id") and not fresh), None)
		if aid:
			entry["agent_id"] = aid
		entry["run_id"] = (prev[0].get("run_id") if prev and not fresh and not restarting else None) or os.urandom(12).hex()
		if prev and not fresh and not restarting:
			entry["added"] = prev[0].get("added", entry["added"])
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
			_append_agent_restart(status_abspath(status))
		write_procs(procs)
	if not quiet:
		print(f"registered agent {name} of {owner} (session pid {me}): {what}" + (f" (replaced {len(prev)} earlier entry)" if prev else "")
		      + (" (tasks %s)" % ",".join("T%d" % n for n in tl) if tl else ""))
	payload = dict(agent=name, owner=owner, what=what, status=status, agent_id=entry.get("agent_id"), replaced=len(prev), status_path=status)
	if tl:
		payload["tasks"] = tl	# 10.2.0, only when linked (payload of unlinked agents unchanged)
		if est:
			payload["est"] = est	# estimate for linked tasks that have none
	plugin_event("agent_add", **payload)


LEDGER = os.path.join(os.path.dirname(PROCS), "token-ledger.jsonl")	# one line per finished agent


VERSION_FALLBACK = "unknown"
VERSION_PATHS = tuple(os.path.join(os.path.dirname(os.path.abspath(__file__)), part, "VERSION") for part in ("", ".."))


def kit_version():
	"""Contents of the VERSION file next to this script (or one folder up = kit checkout root), else "unknown"."""
	for p in VERSION_PATHS:
		try:
			with open(p, encoding="utf-8") as f:
				v = f.read().strip()
			if v:
				return v
		except Exception:
			pass
	return VERSION_FALLBACK


def run_stats(args, quiet=False):
	"""Run session-stats.py (same folder) with ARGS; returns its stdout. Best effort: never raises, never fails the caller.
	Not quiet: prints the output (prefixed lines `stats: ...`)."""
	try:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session-stats.py")
		r = subprocess.run([sys.executable, "-I", path] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90,
		                   env=P.child_env(PROJECT, STATE))
		out = r.stdout.decode("utf-8", "replace")
	except Exception:
		return ""
	if not quiet and out.strip():
		print(out.rstrip())
	return out


def _agent_done_unlock_files(name):
	"""Release the file locks of a finished agent (best effort)."""
	try:
		unlock_files(name, quiet=True)
	except Exception:
		pass


def finish_agent(job, reason, line=None, *, decorated=False, **event):
	"""The one end of the agent JOB (name or agent id) for every path; calling it again is harmless. Returns the entries it ended.

	REASON and what it records in the registry entry:
	  "agent-done"   done + ended (an existing end time stays)
	  "status file"  the same + done_by / final; only when the latest STATUS is final and the entry is not done
	  "archived"     nothing more (the caller has set the `archived` stamp)
	  "orphaned"     ended + orphaned, only when the session is gone; the work is not finished, so no event and no marker
	Then the file claims under the job name and the agent id are released, LINE is printed and the `agent_done` plugin event (fields
	EVENT) is sent once per agent: the marker `finished` (time of the event) prevents a second one. Only the first known token count
	after an event without one is sent too, with `update` true. An entry that was done before it had a marker gets the event from
	`agent-done` only. Work folders are not touched here: callers that may delete them do it afterwards."""
	now = time.strftime("%Y-%m-%d %H:%M:%S")
	names, ended, send, update = {job}, [], reason == "agent-done", False
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		mine = [e for e in procs if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
		if mine:
			send = False
		for e in mine:
			final = status_final(e.get("status"), decorated) if reason == "status file" else None
			if reason == "status file" and (e.get("done") or e.get("archived") or not final or foreground_launcher_alive(e)):
				continue
			if reason == "orphaned" and (e.get("ended") or agent_state(e) != "ORPHANED"):
				continue
			if reason == "archived" and not e.get("archived"):
				continue
			if reason != "orphaned":
				if not e.get("finished"):
					if reason == "agent-done" or not e.get("done"):
						send, e["finished"] = True, now
				elif event.get("tokens") is not None and not e.get("finished_tokens"):
					send = update = True
				if send and event.get("tokens") is not None:
					e["finished_tokens"] = True
			if reason in ("agent-done", "status file"):
				if final:
					e.update(done_by=reason, final=final)
				e["done"] = True
				provider, model_id, kind = _submod("agent_metadata").Sources().resolve(
					{key: event.get(key) for key in ("provider", "model_id", "model", "kind", "tasks", "tokens")}, e)
				for key, value in (("provider", provider), ("model_id", model_id), ("job_kind", kind)):
					if value:
						e[key] = value
				if e.pop("orphaned", None):
					e.pop("ended", None)	# an orphaned agent that resumed and finished: the end is now, not the time it was orphaned
					e.pop("announced", None)
			if reason != "archived" and not e.get("ended"):
				e["ended"] = now
			if reason == "orphaned":
				e["orphaned"] = True
			names.update((e.get("agent"), e.get("agent_id")))
			ended.append(e)
		if ended:
			write_procs(procs)
	if ended or not mine:
		for n in names - {None, ""}:
			_agent_done_unlock_files(n)
	if line:
		print(line)
	if send:
		tasks = event.pop("tasks", None)
		payload = dict(dict(agent=job, tokens=None, model=None, kind=None, ledger_path=LEDGER, reason=reason), **event)
		tasks = tasks or next((list(e["tasks"]) for e in reversed(ended) if e.get("tasks")), None)
		if tasks:
			payload["tasks"] = tasks	# 10.2.0, only when linked
		if update:
			payload["update"] = True
		plugin_event("agent_done", **payload)
	return ended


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
	with open(GUARD, "a+") as g:
		lock_ex(g)
		rows = sf.read_jsonl(LEDGER, sf.is_object, errors="replace")
		run_id = (row or {}).get("run_id")
		key = (row or {}).get("project_id") or agent_project(name) or project_for_tasks(tasks)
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


def agent_done(name, tokens=None, model=None, kind=None, task=None, seconds=None, duration_ms=None, files=None, plus=None, minus=None, assets=None, result=None, rework=None, note=None):
	"""task (10.2.0): "N[,N]" task numbers; explicit wins, else the tasks of the registry entry (agent-add/brief --task). With known
	tokens or time, every linked task gets a "tokens" event in the tasks ledger (task_tokens_add). Time (10.2.0): --seconds /
	--duration-ms, else registration -> now of the registry entry. Model (10.2.0): the exact id is resolved when only an alias is given."""
	if result is not None and result not in ("good", "fixed", "partial", "bad"):
		sys.exit("--result must be good, fixed, partial or bad")
	if rework is not None and not re.fullmatch(r"[0-9]+", str(rework)):
		sys.exit("--rework must be a nonnegative integer")
	tasks = parse_tasks(task) if task else []
	if tokens is not None:
		tokens = parse_count(tokens)
	if seconds is not None:
		seconds = parse_seconds(seconds)
	elif duration_ms is not None:
		seconds = int(round(parse_count(duration_ms) / 1000.0))
	reg = []
	try:
		reg = [e for e in read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))]
	except Exception:
		pass
	if not tasks:
		tasks = next((list(e["tasks"]) for e in reversed(reg) if e.get("tasks")), [])
	handoff = next((e for e in reversed(reg) if not e.get("archived") and agent_state(e) == "HANDOFF"), None)	# a successor continues its job
	if handoff:
		result = "partial"
	stopped = _status_mtime(handoff) if handoff else None
	if seconds is None:
		ent = next((e for e in reversed(reg) if e.get("added") and (not e.get("ended") or e.get("done_by") == "status file" or e.get("orphaned"))), None)
		t0 = _epoch(ent["added"]) if ent is not None else None
		if t0 is not None:	# an agent already closed through its status file ran from registration to that close
			seconds = max(int(((None if ent.get("orphaned") else _epoch(ent.get("ended"))) or stopped or time.time()) - t0), 0)
	from_stats = False
	stats_key = None
	if tokens is None:	# 9.1.0: no --tokens -> take them from the session-stats ledger (best effort)
		try:
			ids = [e.get("agent_id") for e in read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id")) and e.get("agent_id")]
			run_stats(["record"], quiet=True)
			job = re.match(r"t\d+", name.lower())	# stats rows are named by task ("agent:T136 ..."), the job by "t136-..."
			for key in ids + [name] + ([job.group(0)] if job else []):
				out = run_stats(["agent-tokens", str(key)], quiet=True).split()
				if len(out) >= 1 and out[0].isdigit():
					tokens, model, from_stats = int(out[0]), model or (out[1] if len(out) > 1 else None), True
					stats_key = key
					break
		except Exception:
			pass
	dedupe = not reg or any(e.get("finished_tokens") for e in reg)	# the tokens of this run are already in the ledger
	if tokens is None and tasks:	# a late link of a finished agent: its ledger row gets the tasks, its tokens go to them
		old = token_ledger_append(name, None, tasks, dedupe)
		if old and "tokens" in old:
			tokens, model, from_stats = int(old.get("tokens", 0)), model or old.get("model"), False
	entry = reg[-1] if reg else {}
	metadata = _submod("agent_metadata")
	provider, model_id, kind = metadata.Sources().resolve(
		dict(agent=name, model=model, kind=kind, tasks=tasks, tokens=tokens, agent_id=stats_key), entry)
	model = metadata.known(model, model_id, entry.get("brief_model")) or None
	record = tokens is not None or model is not None or result is not None or note is not None or rework is not None
	if record:
		row = {"project_id": entry.get("project_id") or project_for_tasks(tasks),
		       "time": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": name, "provider": provider or "?",
		       "model": model or "?", "kind": kind or "?"}
		effort = entry.get("launch_effort", entry.get("brief_effort"))
		if effort:
			row["effort"] = effort
		if entry.get("run_id"):
			row["run_id"] = entry["run_id"]
		if tokens is not None:
			row["tokens"] = int(tokens)
		if result:
			row["result"] = result
		if rework is not None:
			row["rework"] = int(rework)
		if note is not None:
			row["note"] = note
		if tasks:
			row["tasks"] = tasks	# 10.2.0: linked rows; rows without "tasks" are the unlinked agents of ledger-stats / tokens
		if seconds is not None:
			row["seconds"] = seconds	# 10.2.0
		if model_id and model_id != model:
			row["model_id"] = model_id	# 10.2.0
		if entry.get("agent_id"):
			row["agent_id"] = entry["agent_id"]
		if from_stats and stats_key:
			row["from_stats"] = True	# the dashboard counts the matching session-stats row once
			row["agent_id"] = stats_key
			row["transcript"] = "agent-%s" % stats_key
		old = token_ledger_append(name, row, tasks, dedupe)
		if old and "tokens" in old:	# a repeated agent-done: the ledger row stays single, a late --task links the existing row
			print(f"NOTE: the token ledger already holds {int(old.get('tokens', 0)):,} tokens of agent {name}: not added again"
			      + (f"; linked to {','.join('T%d' % n for n in tasks)}" if tasks and not old.get("tasks") else ""))
			tokens, model, kind = int(old.get("tokens", 0)), model or old.get("model"), kind or old.get("kind")
	if not reg:
		print(f"WARNING: agent {name} is not in the registry (nothing to close; check the name)", file=sys.stderr)
	line = f"agent {name} {'handed off, its job stays open' if handoff else 'marked done'}" + (f" ({int(tokens):,} tokens{' from the stats ledger' if from_stats else ''}, {model or '?'}, {kind or '?'})" if tokens is not None else "")
	ledger_name = name
	if handoff:	# not done: no end in the registry, no event; its own name in the tasks ledger, so the successor's tokens count too
		ledger_name = "%s handoff %s" % (handoff["agent"], handoff.get("agent_id") or time.strftime("%m%d-%H%M%S", time.localtime(stopped)))
		print(line + handoff_hint(handoff))
	else:
		finish_agent(name, "agent-done", line, tokens=int(tokens) if tokens is not None else None, model=model, kind=kind or None,
		             provider=provider or None, model_id=model_id or None, tasks=tasks)
	if tasks:
		if tokens is None:
			print("tasks %s: no token count known (no --tokens, nothing in the stats ledger); add it with `master.py t-tokens %s TOKENS --agent %s`"
			      % (",".join("T%d" % n for n in tasks), ",".join(str(n) for n in tasks), name))
		if tokens is not None or seconds is not None:
			try:
				task_tokens_add(tasks, int(tokens) if tokens is not None else None, agent=ledger_name, model=model or model_id, agent_kind=kind,
				                strict=False, seconds=seconds, skip_recorded=True)	# 10.8.1: no second record after t-tokens --agent
			except SystemExit as ex:	# never fail agent-done over the tasks ledger
				print(f"WARNING: tokens not written to the tasks ledger: {ex}", file=sys.stderr)
		size = {k: int(parse_count(v)) for k, v in (("files", files), ("plus", plus), ("minus", minus), ("assets", assets)) if v is not None}
		if size:	# 10.2.0: change size goes to the first linked task (no split)
			try:
				item_event("t", tasks[0], "size", dict(size, agent=name))
			except SystemExit as ex:
				print(f"WARNING: change size not written to the tasks ledger: {ex}", file=sys.stderr)
	_submod("index_use").done(name, reg)
	if not handoff:
		_submod("work_sweep").complete(name)	# removes the work folder and the copy of this agent when nothing keeps them (else prints why)
	if os.environ.get("MASTER_NO_STATS") != "1":
		try:
			run_stats(["brief"])
		except Exception:
			pass
	try:
		build_hint()	# 9.6.0: last code agent done + build stale -> "compile now"
	except Exception:
		pass



def active_agent(e, state=None):
	"""The dashboard and message writer must agree even when a paused worker's owner is still alive."""
	foreground = bool(e.get("launcher_pid") and not e.get("worker_exit"))
	status = status_last(e.get("status"))
	return (e.get("kind") == "agent" and not e.get("archived") and not e.get("idle") and
	        not ("launcher_pid" in e and not foreground) and
	        (state or agent_state(e)) == "RUNNING" and
	        str(e.get("state") or "running").upper() in ("RUNNING", "ACTIVE", "WORKING", "IN_PROGRESS") and
	        not re.match(r"^STATUS:\s*(IDLE|PAUSED|BLOCKED|WAITING|STOPPED|CANCELLED|ARCHIVED)\b", status, re.I) and
	        (foreground or not STATUS_FINAL.match(status.upper())))


def foreground_launcher_alive(e):
	"""A foreground job is owned by its launcher until dispatch and receipts finish."""
	pid, start = e.get("launcher_pid"), e.get("launcher_lstart")
	return bool(pid and (proc_alive(dict(pid=pid, lstart=start)) if start else PC.pid_alive(pid) is True))


def agent_state(e, status_line=None):
	"""RUNNING (owner session alive, not done), DONE, HANDOFF (stopped at its context limit, a successor continues the job), or ORPHANED
	(owner session gone before done)."""
	if foreground_launcher_alive(e):
		return "RUNNING"
	if e.get("done") or (status_final(e.get("status")) if status_line is None else STATUS_FINAL.match(status_line)):
		return "DONE"
	if (status_handoff(e.get("status")) if status_line is None else re.match(r"STATUS: HANDOFF\b", status_line)):
		return "HANDOFF"
	if e.get("worker_exit"):
		return "DONE"
	if e.get("pid") is None:	# registered without a session pid (unsupported host): only the status file can end it
		return "RUNNING"
	return "RUNNING" if proc_alive(e) else "ORPHANED"


# ---- status-file driven state (a finished agent is detected from its status file) ----
STATUS_FINAL = re.compile(r"^STATUS: (DONE|FAILED|PARTIAL)\b.*$")


def _append_agent_restart(path):
	"""Supersede the prior run's status by appending the follow-up marker, preserving its report and line endings."""
	with open(path, "a+b") as status:
		newline = b"\n"
		if status.seek(0, os.SEEK_END):
			status.seek(max(0, status.tell() - 8192))
			if b"\r\n" in status.read():
				newline = b"\r\n"
		status.write(newline + (time.strftime("%Y-%m-%d %H:%M:%S") + " Follow-up started.").encode() + newline)


def status_abspath(p):
	"""Absolute path of a status file, or None."""
	if not p:
		return None
	return p if os.path.isabs(p) else os.path.join(REPO, p)


def _status_lines(p, nbytes=16384):
	"""Last lines of a status file (reads only its tail)."""
	p = status_abspath(p)
	if not p:
		return []
	try:
		with open(p, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			return [l.rstrip() for l in f.read().decode("utf-8", "replace").splitlines()]
	except Exception:
		return []


def status_final(p, decorated=False):
	"""Return the latest STATUS line if it declares the agent finished."""
	line = PC.latest_agent_status(status_abspath(p), decorated=decorated)
	return line if line and STATUS_FINAL.match(line) else None


def status_handoff(p):
	"""True when the latest STATUS declares a handoff."""
	return bool(re.match(r"STATUS: HANDOFF\b", PC.latest_agent_status(status_abspath(p)) or ""))


def _status_mtime(e):
	"""Time of the last change of the status file of the registry entry E (now when it cannot be read)."""
	try:
		return os.path.getmtime(status_abspath(e.get("status")))
	except (OSError, TypeError):
		return time.time()


def handoff_hint(e):
	"""The next step for the registry entry E of an agent in the state HANDOFF."""
	return f" -> start its successor: master.py brief {e['agent']} --continue"


def status_last(p):
	"""Last `STATUS:` line, else last non-empty (log) line of the status file."""
	line = PC.latest_agent_status(status_abspath(p))
	return (line or next((l.strip() for l in reversed(_status_lines(p)) if l.strip()), ""))[:140]


def sync_status_done(decorated=False):
	"""Mark agents whose latest STATUS is DONE, FAILED or PARTIAL and return the newly marked entries."""
	procs = read_procs()
	owners = {l.get("owner") for l in read_file_locks(prune=False).values() if isinstance(l, dict)} - {None, ""}
	for e in procs:	# claims left behind when the lease was missed after the agent was marked done
		if e.get("kind") == "agent" and e.get("done"):
			for n in {e.get("agent"), e.get("agent_id")} & owners:
				_agent_done_unlock_files(n)
	cand = [e for e in procs if e.get("kind") == "agent" and not e.get("done") and not e.get("archived")
	        and not foreground_launcher_alive(e) and status_final(e.get("status"), decorated)]
	if not cand:
		return []
	newly = []
	for e in cand:
		newly += finish_agent(e.get("agent"), "status file", decorated=decorated)
	try:
		forward_done_reports(decorated=decorated)	# the current master gets the report once, also when the owner session is no longer master
	except Exception:
		pass
	return newly


def done_report_text(e, n=6):
	"""The agent's final report from its status file: its 6 report lines (DONE .. COST, the last complete block) when present, else the
	last N non-empty lines; each line cut to 300 characters."""
	lines = [l.strip() for l in _status_lines(e.get("status"), 65536) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	labels = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")
	rep = [l for l in lines if re.match(r"^\W*(%s)\W*:" % "|".join(labels), l, re.I)]
	tail = rep[-len(labels):] if len(rep) >= len(labels) else lines[-n:]
	return "\n".join(l[:300] for l in tail)


def forward_done_reports(hours=6, decorated=False):
	"""Post the final report of each agent whose latest STATUS is final (changed within HOURS) to the inbox of the
	CURRENT master, once per agent (registry marker `reported`, set after the post; `reporting` = time of a post in progress, a claim older than 120 s is taken over, so a process killed before its post loses no report). Nothing is posted when the agent's owner is the current master (it
	sees the report through proc-wait/status-all itself) or when no live named master exists; the marker is set in those cases too.
	Return the number of posts."""
	now = time.time()
	cand = []
	for e in read_procs():
		if (e.get("kind") != "agent" or e.get("archived") or e.get("reported") or
		    foreground_launcher_alive(e) or not status_final(e.get("status"), decorated)):
			continue
		if now - float(e.get("reporting") or 0) < 120:
			continue	# another process is posting it
		if e.get("done") and e.get("done_by") != "status file":
			continue	# closed by agent-done: the owner has handled the report
		sp = status_abspath(e.get("status"))
		try:
			if now - os.path.getmtime(sp) > hours * 3600:
				continue
		except Exception:
			continue
		cand.append(e)
	if not cand:
		return 0
	claimed = []
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		for e in procs:
			if any(e.get("agent") == c.get("agent") and e.get("status") == c.get("status") for c in cand) and not e.get("reported") and now - float(e.get("reporting") or 0) >= 120:
				e["reporting"] = now
				claimed.append(dict(e))
		if claimed:
			write_procs(procs)
	def settle(entries, sent):
		"""Clear the `reporting` claim of ENTRIES; SENT entries get the `reported` marker, the others are retried by the next call."""
		with open(GUARD, "a+") as g:
			lock_ex(g, PC.state_files().COMMAND_WAIT)	# also in a hook: a claim left in place would hold the report back for 120 s
			procs = read_procs()
			for e in procs:
				if any(e.get("agent") == c.get("agent") and e.get("status") == c.get("status") for c in entries):
					e.pop("reporting", None)
					if sent:
						e["reported"] = time.strftime("%Y-%m-%d %H:%M:%S")
			write_procs(procs)

	lock = read_lock()
	master = (lock or {}).get("name")
	if not lock or owner_state(lock) != "alive" or not master:
		settle(claimed, True)
		return 0
	import io
	posted = 0
	failed = []
	sent = []
	for e in claimed:
		if e.get("owner") == master:
			sent.append(e)
			continue
		text = "AGENT %s %s (owner %s): %s\n%s" % (e.get("agent"), (status_final(e.get("status")) or "DONE").replace("STATUS: ", ""),
		                                           e.get("owner"), e.get("status"), done_report_text(e))
		saved, sys.stdout = sys.stdout, io.StringIO()
		err = None
		try:
			if PROJECTS:
				post("agent-report", text, project_id=e["project_id"])
			else:
				post("agent-report", text)
			posted += 1
			sent.append(e)
		except BaseException as ex:
			err = ex
		finally:
			sys.stdout = saved
		if err is not None:
			print("forward_done_reports: %r" % err, file=sys.stderr)
			failed.append(e)
	settle(sent, True)
	if failed:	# a failed post keeps the report unforwarded: the next call retries
		settle(failed, False)
	return posted


def _skip_dirs():
	"""Top-level repo folders never looked into (TOOLING["skip_dirs"])."""
	return tuple(TOOLING.get("skip_dirs", ()))


def recent_files(e, n=3):
	"""Newest N files of an agent's work: tools/<job>/ (job = agent name and status-file stem) and repo files named in its status
	file. mtime only; no repo-wide walk; never walks TOOLING["skip_dirs"] (single files named in the status file are only stat-ed)."""
	jobs = {e.get("agent") or ""}
	if e.get("status"):
		jobs.add(os.path.splitext(os.path.basename(e["status"]))[0])
	files = set()
	for j in jobs:
		d = os.path.join(REPO, "tools", j)
		if j and os.path.isdir(d):
			k = 0
			for root, dirs, fs in os.walk(d):
				dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git")]
				for f in fs:
					files.add(os.path.join(root, f))
					k += 1
				if k > 2000:
					break
	text = "\n".join(_status_lines(e.get("status"), 65536))
	for m in list(re.finditer(r"(?<![\w/.~-])((?:[\w.-]+/)+[\w.-]+\.\w{1,10})\b", text))[:300]:
		rel = m.group(1)
		if rel.split("/", 1)[0] in _skip_dirs():
			continue
		p = os.path.join(REPO, rel)
		if os.path.isfile(p):
			files.add(p)
	st = status_abspath(e.get("status"))
	files.discard(st)
	try:	# only files changed since the agent was registered
		since = time.mktime(time.strptime(e.get("added", ""), "%Y-%m-%d %H:%M:%S"))
	except Exception:
		since = 0
	out = []
	for p in files:
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if t >= since:
			out.append((t, p))
	return [(t, rel_repo_path(p)) for t, p in sorted(out, reverse=True)[:n]]


def _ago(t):
	"""Age of a timestamp as `N min` or `N h`."""
	m = int((time.time() - t) / 60)
	return f"{m} min" if m < 120 else f"{m // 60} h"


def adopt(master):
	"""Master takes over every live registered process; prints them."""
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		live = []
		with proc_table_snapshot():	# read after the registry: it holds every registered process that still runs
			for e in procs:
				if e.get("kind") == "agent":
					if agent_state(e) != "DONE" and not e.get("archived"):
						if e.get("owner") == master and agent_state(e) == "ORPHANED" and session_pid():	# restarted session of the same master: re-own
							e["pid"], e["lstart"] = session_pid(), proc_start_time(session_pid())
						live.append(e)
					continue
				if proc_alive(e):
					if e["owner"] != master:
						e.setdefault("adopted_from", []).append(e["owner"])
						e["owner"] = master
					live.append(e)
				else:
					e["ended"] = e.get("ended") or time.strftime("%Y-%m-%d %H:%M:%S")
		write_procs(procs)
	return live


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


def procs_list(show_all=False):
	"""Print the registered processes and agents (state, owner, status file, copy folder, recent files); show_all adds finished ones."""
	for e in sync_status_done():
		print(f"agent {e['agent']} DONE (status file): {e.get('final')} -> master.py agent-done {e['agent']} --tokens N --model M --kind K (ledger)")
	procs = read_procs()
	if not procs:
		print("no registered processes")
	for e in procs:
		tag = "[" + e.get("project_id", "home") + "] " if PROJECTS else ""
		if e.get("archived") and not show_all:
			continue
		if e.get("kind") == "agent":
			st = agent_state(e)
			if st == "DONE" and not show_all:
				continue
			sp = status_abspath(e.get("status"))
			hint = " -> owner session gone: start a FRESH agent from its status file" if st == "ORPHANED" else handoff_hint(e) if st == "HANDOFF" else ""
			if st == "RUNNING" and sp and os.path.exists(sp) and time.time() - os.path.getmtime(sp) > 3600:
				hint = " -> QUIET > 1 h: ask the owner session"
			if e.get("archived"):
				hint += f" [archived {e['archived']}]"
			mt = ""
			if sp and os.path.exists(sp):
				mt = f", status file updated {int((time.time() - os.path.getmtime(sp)) / 60)} min ago"
			print(f"{tag}agent {e['agent']} {st}{unassigned_tag(e)} owner {e['owner']} (session pid {e['pid']}){mt}: {e['what']}{hint}")
			if e.get("status"):
				print(f"    status file: {e['status']}")
			cp = _submod("copies").copy_path(e["agent"]) if os.path.isfile(os.path.join(STATE, "copies.json")) else None	# 10.10.0
			if cp:
				print(f"    copy: {cp}")
			if st == "RUNNING":
				rf = recent_files(e)
				if rf:
					print("    recent: " + ", ".join(f"{p} ({_ago(t)} ago)" for t, p in rf))
			continue
		up = proc_alive(e)
		if not up and not show_all:
			continue
		state = "RUNNING" if up else f"ended {e.get('ended', '?')}"
		print(f"{tag}pid {e['pid']} {state} owner {e['owner']}{' (adopted from ' + ','.join(e['adopted_from']) + ')' if e.get('adopted_from') else ''}"
		      f"{' detached' if e.get('detached') else ' CHILD of a session (dies with it)'}: {e['what']}")
		for l in tail(e["log"]) if e.get("log") else []:
			print(f"    log| {l}")
		if e.get("status"):
			print(f"    status file: {e['status']}")
	handover_stale_line()


def status_all(full=False):
	"""Print agents that need attention, or the detailed agent and status-file list."""
	newly = sync_status_done(decorated=True)
	procs = read_procs()
	agents = [e for e in procs if e.get("kind") == "agent" and not e.get("archived")]
	closed = {t_num(t) for t in t_load()[2]}
	succeeded = {(e.get("project_id", "home"), _norm_status(p)) for e in agents for p in e.get("continues", [])
	             if _norm_status(p) != _norm_status(e.get("status"))}
	rows = []
	active_paths = set()
	for e in agents:
		path = _norm_status(e.get("status"))
		line = PC.latest_agent_status(path, decorated=True) or ""
		st = agent_state(e, line)
		if not foreground_launcher_alive(e):
			marker = re.match(r"^STATUS: (FAILED|PARTIAL|HANDOFF)\b", line)
			if marker:
				st = marker[1]
			elif line and not line.startswith("STATUS:") and st in ("DONE", "HANDOFF"):
				st = "RUNNING" if e.get("pid") is None or proc_alive(e) else "ORPHANED"
		if st == "DONE":
			continue
		active_paths.add(path)
		handoff_pending = st == "HANDOFF" and ((e.get("project_id", "home"), path) not in succeeded
		                  and not _linked_tasks_closed(e.get("tasks"), closed))
		if not full and st == "HANDOFF" and not handoff_pending:
			continue
		rows.append((e, st, line, handoff_hint(e) if handoff_pending else ""))
	helpers = {} if full else None
	reports = [r for r in unregistered_status_files(procs=procs, include_old_registered=True, helpers=helpers) if r[0] not in active_paths]
	if full:
		for e in newly:
			if (e.get("final") or "").startswith("STATUS: DONE"):
				print(f"{e['agent']}: DONE (status file) | {e.get('final')}")
		unreg_lines(rows=reports)
	if not rows and not reports:
		print("no running agents")
	for e, st, line, hint in rows:
		sp = status_abspath(e.get("status"))
		if sp and os.path.exists(sp):
			age = time.time() - os.path.getmtime(sp)
			if st == "RUNNING" and age > 3600:
				st = "QUIET"
			print(f"{e['agent']} {st}{unassigned_tag(e)} ({e['owner']}), status {_ago(os.path.getmtime(sp))} old | {(line or status_last(sp))[:140]}{hint}")
		else:
			print(f"{e['agent']} {st}{unassigned_tag(e)} ({e['owner']}), no status file{' ' + e['status'] if e.get('status') else ''}")
	free = [e for e, _, _, _ in rows if not e.get("tasks")]
	if free:
		print(f"unassigned: {len(free)} of {len(rows)} running agent(s) have no task (agent-add --from NAME AGENT WHAT --status FILE --task N)")
	if not full:
		proven = finished_without_status(agents, closed, reports)
		unreg_lines(rows=[r for r in reports if r[3] == "NO STATUS LINE" and r[0] not in proven])
	_submod("ledger").list_task_waits()
	_submod("ledger").print_unhandled_answers()
	if full:
		for primary, notes in sorted(helpers.items()):
			print(f"{os.path.splitext(os.path.basename(primary))[0]} helper files: {', '.join(sorted(notes))}")
		try:
			close_lines()
		except Exception:
			pass
	plugin_print("status")
	if not full:
		print(f"{len(proven)} finished without a status line, {sum(r[3] == 'UNREGISTERED' for r in reports)} unregistered (status-all --full)")


def _linked_tasks_closed(tasks, closed):
	"""Whether there is at least one linked task and every linked task is closed."""
	return bool(tasks) and closed.issuperset(tasks)


def _looks_finished(p):
	"""Recognize a terminal status or a complete legacy report."""
	line = PC.latest_agent_status(status_abspath(p), decorated=True)
	if line and (STATUS_FINAL.match(line) or not line.startswith("STATUS:") or line.startswith("STATUS: HANDOFF")):
		return bool(STATUS_FINAL.match(line))
	lines = [l.strip() for l in _status_lines(p) if l.strip()]
	while lines and lines[-1].startswith("TOKENS:"):
		lines.pop()
	return _ends_with_report(lines)


_REPORT_LABELS = ("DONE", "CHECKS", "JUDGEMENT CALLS", "RULES", "QUESTIONS", "COST")


def _ends_with_report(lines):
	"""T80: the tail is a complete 6-line report (DONE .. COST, in order, last non-empty line = COST) = the agent finished (old briefs)."""
	if not lines or not re.match(r"^\W*COST\W*:", lines[-1], re.I):
		return False
	i = len(_REPORT_LABELS) - 1
	for l in reversed(lines[-30:]):
		if re.match(r"^\W*%s\W*:" % _REPORT_LABELS[i], l, re.I):
			if i == 0:
				return True
			i -= 1
	return False


def _status_entries(procs):
	"""Group agent registry entries by normalized status path."""
	entries = {}
	for e in procs:
		if e.get("kind") == "agent" and e.get("status"):
			entries.setdefault(_norm_status(e["status"]), []).append(e)
	return entries


def _status_parent(p, entries):
	"""Return the closest registered primary status file of a suffixed helper."""
	p = _norm_status(p)
	if p in entries:
		return None
	folder = os.path.dirname(p)
	stem, ext = os.path.splitext(os.path.basename(p))
	for i in range(len(stem) - 2, 0, -1):
		if stem[i] in "-_.":
			parent = os.path.join(folder, stem[:i] + ext)
			if parent in entries:
				return parent
	return None


def unregistered_status_files(hours=24, *, procs=None, include_old_registered=False, helpers=None):
	"""9.3.0 (kit gap 1+2): agent status files (TOOLING["status_dir"]/*.md) changed in the last HOURS without a final
	`STATUS: DONE|FAILED ...` line and with no live registry entry: "UNREGISTERED" (no entry at all: an agent started without agent-add
	was invisible to claim/status-all) or "NO STATUS LINE" (the registry marks it done, the agent never wrote STATUS: died silently?).
	Returns [(path, mtime, quiet, kind)], newest first, then by name; quiet = not updated for over 1 h."""
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	entries = _status_entries(read_procs() if procs is None else procs)
	now = time.time()
	out = []
	for p in glob.glob(os.path.join(sdir, "*.md")):
		p = _norm_status(p)
		es = entries.get(p, [])
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > hours * 3600 and not (include_old_registered and es):
			continue
		parent = _status_parent(p, entries)
		if parent:
			if helpers is not None:
				helpers.setdefault(parent, []).append(os.path.basename(p))
			continue
		if _looks_finished(p):
			continue
		if any(not e.get("done") and not e.get("archived") for e in es):
			continue	# registered and not done: status-all shows it as RUNNING/QUIET/ORPHANED
		if es and all(e.get("archived") for e in es):
			continue
		out.append((p, t, now - t > 3600, "NO STATUS LINE" if es else "UNREGISTERED"))
	return sorted(out, key=lambda x: (-x[1], x[0]))


def finished_without_status(agents, closed_tasks, reports):
	"""Map status files to done agents with a recorded result and only closed linked tasks."""
	paths = {p for p, _, _, kind in reports if kind == "NO STATUS LINE"}
	if not paths or not closed_tasks:
		return {}
	sf = PC.state_files()
	try:
		ledger_rows = sf.read_jsonl(LEDGER, sf.is_object, errors="replace")
	except OSError as ex:
		print("WARNING: could not read recorded agent results: %s" % ex, file=sys.stderr)
		ledger_rows = []
	runs = {}
	for row in agent_runs([r for _, r, _ in ledger_rows if r]):
		key = (row.get("project_id", "home"), row.get("agent"))
		runs[key] = row
		if row.get("run_id"):
			runs[key + (row["run_id"],)] = row
	finished = {}
	known = _submod("agent_metadata").known
	latest = {_norm_status(e.get("status")): e for e in agents if e.get("kind") == "agent" and not e.get("archived")}
	for path, e in latest.items():
		if path not in paths or not e.get("done"):
			continue
		line = PC.latest_agent_status(path, decorated=True)
		if line and (not line.startswith("STATUS:") or line.startswith("STATUS: HANDOFF") or STATUS_FINAL.match(line)):
			continue
		key = (e.get("project_id", "home"), e.get("agent"))
		run_id = e.get("run_id")
		run = runs.get(key + (run_id,) if run_id else key, {})
		if run and not run_id and run.get("time") and e.get("added") and run["time"] < e["added"]:
			continue
		tasks = set(e.get("tasks") or ()) | set(run.get("tasks") or ())
		if known(e.get("result"), run.get("result")) and _linked_tasks_closed(tasks, closed_tasks):
			finished[path] = e
	return finished


def unreg_lines(claim_view=False, rows=None):
	"""Print the unregistered / no-STATUS status files (status-all: one line each; claim: one summary line). Returns how many."""
	rows = unregistered_status_files() if rows is None else rows
	if not rows:
		return 0
	stem = lambda p: os.path.splitext(os.path.basename(p))[0]
	if claim_view:
		unreg = [stem(p) for p, t, q, k in rows if k == "UNREGISTERED"]
		nost = [stem(p) for p, t, q, k in rows if k != "UNREGISTERED"]
		quiet = [stem(p) for p, t, q, k in rows if q]
		print(f"UNREGISTERED: {len(unreg)} agent status file(s) changed in 24 h without a final STATUS line and not in the registry"
		      + (": " + ", ".join(unreg[:12]) + (" ..." if len(unreg) > 12 else "") if unreg else "")
		      + (f"; marked done but NO STATUS LINE: {', '.join(nost[:12])}" if nost else "")
		      + (f"; QUIET > 1 h: {', '.join(quiet[:12])}" if quiet else "") + " -> `master.py status-all`; register live ones with agent-add"
		      + (f"; after checking their results close the dead ones: `master.py archive {' '.join(nost[:12])}`" if nost else ""))
		return len(rows)
	for p, t, q, k in rows:
		rel = PC.posix_path(rel_repo_path(p))
		how = (f"not in the registry: `master.py agent-add --from OWNER JOB \"what\" --status {rel}`" if k == "UNREGISTERED" else
		       "registry says done, but the agent never wrote its STATUS line: died silently? check its result, start a fresh agent if needed")
		line = PC.latest_agent_status(p, decorated=True) or status_last(p)
		print(f"{stem(p)} {'QUIET > 1 h ' if q else ''}{k} ({how}), status {_ago(t)} old | {line[:140]}")
	return len(rows)


def load_limit_reason(load):
	"""Describe measured 1-minute load above the configured threshold, or return an empty string."""
	tooling = CONFIG.get("tooling")
	lim = float(tooling.get("max_load", TOOLING["max_load"]) if isinstance(tooling, dict) else TOOLING["max_load"])
	return f"1-minute load {load:.1f} > {lim:g}" if load is not None and load > lim else ""


def load_warnings(skip_agent=None):
	"""Warn about high 1-minute load or a configured heavy-agent count. Never blocks."""
	ld = load_1min()
	if ld is None:
		print("# load check: no load average available on this system: skipped", file=sys.stderr)
	elif reason := load_limit_reason(ld):
		print(f"WARNING: {reason}: start no further heavy agent now (wait, or lower the priority and run one heavy job)", file=sys.stderr)
	maxa = int(TOOLING.get("max_heavy_agents", 0))
	if maxa <= 0:
		return
	try:
		run = [e for e in read_procs() if e.get("kind") == "agent" and not e.get("archived") and e.get("agent") != skip_agent
		       and agent_state(e) == "RUNNING"]
	except Exception:
		run = []
	if len(run) >= maxa:
		print(f"WARNING: {len(run)} agents registered RUNNING (limit {maxa} heavy agents): "
		      + ", ".join(e.get("agent", "?") for e in run[:8]) + " -> wait for one to finish", file=sys.stderr)


def archive(names=(), before=None, keep_dir=False, force=False):
	"""Mark agents archived (kept in the registry; procs/status-all/proc-wait skip them, `procs --all` shows them).
	names: agent names/ids; before: archive every ORPHANED agent added before this date (YYYY-MM-DD[ HH:MM]).
	A RUNNING agent is refused unless FORCE; the work folder of a job on the keep-list (keep_match) is never removed."""
	stamp = time.strftime("%Y-%m-%d %H:%M:%S")
	done = []
	dirs = []
	matched = set()
	refused = []
	with open(GUARD, "a+") as g:
		lock_ex(g)
		procs = read_procs()
		for e in procs:
			if e.get("kind") != "agent" or e.get("archived"):
				continue
			nm = e.get("agent", "")
			base = re.sub(r"-\d{8}$", "", nm)	# "job" also matches "job-YYYYMMDD"
			hit = nm in names or base in names or (e.get("agent_id") and e.get("agent_id") in names)
			if hit:
				matched.update(n for n in names if n in (nm, base, e.get("agent_id")))
			if not hit and before and e.get("added", "9999") < before and agent_state(e) == "ORPHANED":
				hit = True
			if hit and not force and agent_state(e) == "RUNNING":
				refused.append(e["agent"])
				continue
			if hit:
				e["archived"] = stamp
				done.append(e["agent"])
				if e.get("work_dir"):
					dirs.append((e["agent"], e["work_dir"]))
		write_procs(procs)
	for agent in done:
		finish_agent(agent, "archived")
	missing = [n for n in names if n not in matched]
	print(f"archived {len(done)} agent(s): {', '.join(done) or '-'}" + (f"; not found/already archived: {', '.join(missing)}" if missing else ""))
	if refused:
		print(f"not archived (RUNNING, use --force): {', '.join(refused)}")
	if not keep_dir:
		keep = keep_jobs() if dirs else {}
		for agent, d in dirs:
			why = keep_match(agent, keep)
			if why:
				print(f"work dir kept (keep-list: {'; '.join(why)}): {d}")
				continue
			with open(GUARD, "a+") as g:
				lock_ex(g)
				print(remove_work_dir(d, job=agent))


# ---- handover age (warns when the handover file is stale after big changes) ----
HANDOVER = CONFIG.get("handover_file") or next((f for f in PROTECTED_FILES if "handover" in os.path.basename(f).lower()), "docs/handover.md")
STALE_FILES, STALE_HOURS = 25, 3


HANDOVER_WALK_SECONDS, HANDOVER_WALK_FILES = 2.0, 200000
HANDOVER_SKIP_NAMES = (".git", ".state", "node_modules", "__pycache__", ".venv", "venv")
HANDOVER_CAPPED = False	# True when the last handover_age() walk stopped at its time or file cap (the count is then a lower bound)


def handover_age():
	"""(minutes since docs/handover.md changed, files changed after it, 0) or None. Walks the project with os.scandir (no git), skips
	HANDOVER_SKIP_NAMES and TOOLING["skip_dirs"], and stops after HANDOVER_WALK_SECONDS or HANDOVER_WALK_FILES files
	(HANDOVER_CAPPED is then True and the count a lower bound)."""
	global HANDOVER_CAPPED
	hp = os.path.join(REPO, HANDOVER)
	try:
		ht = os.path.getmtime(hp)
	except OSError:
		return None
	skip_top = _skip_dirs()
	deadline = time.time() + HANDOVER_WALK_SECONDS
	changed = seen = 0
	HANDOVER_CAPPED = False
	stack = [REPO]
	while stack and not HANDOVER_CAPPED:
		try:
			with os.scandir(stack.pop()) as it:
				entries = list(it)
		except OSError:
			continue
		for en in entries:
			try:
				if en.is_dir(follow_symlinks=False):
					if en.name in HANDOVER_SKIP_NAMES or (en.path == os.path.join(REPO, en.name) and en.name in skip_top):
						continue
					stack.append(en.path)
					continue
				seen += 1
				if en.is_file(follow_symlinks=False) and en.stat(follow_symlinks=False).st_mtime > ht and os.path.abspath(en.path) != os.path.abspath(hp):
					changed += 1
			except OSError:
				continue
			if seen >= HANDOVER_WALK_FILES or (seen % 256 == 0 and time.time() > deadline):
				HANDOVER_CAPPED = True
				break
	return int((time.time() - ht) / 60), changed, 0


def handover_stale_line(always=False):
	"""Print the HANDOVER STALE (or, with ALWAYS, ok) line from handover_age()."""
	try:
		a = handover_age()
	except Exception:
		return
	if not a:
		return
	mins, tracked, untracked = a
	plugin_event("handover_check", file=HANDOVER, handover_path=HANDOVER, minutes=mins, tracked=tracked, untracked=untracked,
	             stale=bool(tracked > STALE_FILES or mins > STALE_HOURS * 60))
	if tracked > STALE_FILES or mins > STALE_HOURS * 60:
		print(f"HANDOVER STALE: {HANDOVER} changed {mins} min ago, {tracked}{'+' if HANDOVER_CAPPED else ''} files changed after it -> rewrite it")
	elif always:
		print(f"handover ok: {HANDOVER} changed {mins} min ago, {tracked}{'+' if HANDOVER_CAPPED else ''} files changed after it")
	handover_size_line(always)


# ---- 9.7.0: handover size check + start-load meter (the handover is loaded into EVERY session and agent) ----
HANDOVER_LIMITS = {"max_lines": 60, "max_chars": 5000}
HANDOVER_LIMITS.update(CONFIG.get("handover", {}))


def handover_size_line(always=False):
	"""Warn when the handover file is over ~60 lines or ~5k chars (config "handover": {"max_lines", "max_chars"})."""
	try:
		with open(os.path.join(REPO, HANDOVER), encoding="utf-8", errors="replace") as f:
			txt = f.read()
	except OSError:
		return
	n, c = len(txt.splitlines()), len(txt)
	if n > HANDOVER_LIMITS["max_lines"] or c > HANDOVER_LIMITS["max_chars"]:
		print(f"HANDOVER TOO BIG: {HANDOVER} has {n} lines / {c} chars (limit {HANDOVER_LIMITS['max_lines']} lines / "
		      f"{HANDOVER_LIMITS['max_chars']} chars; it is loaded into every session and agent) -> rewrite it from {HANDOVER_TEMPLATE}, "
		      f"history goes to the topic docs / status files")
	elif always:
		print(f"handover size ok: {n} lines / {c} chars")


def _start_imports(path, seen, out):
	"""CLAUDE.md style chain: the file plus every line `@relative/path` (recursively)."""
	path = os.path.normpath(path)
	if path in seen or not os.path.isfile(path):
		return
	seen.add(path)
	out.append(path)
	try:
		lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
	except OSError:
		return
	for l in lines:
		m = re.match(r"^@(\S+)\s*$", l.strip())
		if m:
			_start_imports(os.path.join(os.path.dirname(path), os.path.expanduser(m.group(1))), seen, out)


def start_load():
	"""Characters / ~tokens (chars/4) of every file auto-loaded at session start, with a total. Config "start_load":
	{"files": [extra paths], "memory_index": path, "token_chars": 4}."""
	cfg = CONFIG.get("start_load", {})
	paths, seen = [], set()
	for f in P.instruction_files():
		_start_imports(os.path.join(REPO, f), seen, paths)
	for f in [HANDOVER, CONFIG.get("hard_rules_file", "docs/hard-rules.md")] + list(cfg.get("files", [])):
		_start_imports(os.path.join(REPO, f), seen, paths)
	for skill_root in P.project_dirs():
		for f in sorted(glob.glob(os.path.join(REPO, skill_root, "skills", "*", "SKILL.md"))):
			_start_imports(f, seen, paths)
	for mem in ([cfg["memory_index"]] if cfg.get("memory_index") else P.memory_indexes(REPO)):
		_start_imports(os.path.expanduser(mem), seen, paths)
	per = int(cfg.get("token_chars", 4))
	total = 0
	rows = []
	for p in paths:
		c = len(open(p, encoding="utf-8", errors="replace").read())
		total += c
		rows.append((c, rel_repo_path(p) if p.startswith(REPO) else p))
	for c, name in sorted(rows, reverse=True):
		print(f"{c:8d} chars ~{c // per:6d} tokens  {name}")
	print(f"{total:8d} chars ~{total // per:6d} tokens  START LOAD TOTAL ({len(rows)} files; the master reads more: claim checklist, todo-open)")
	return total


def _load_rows(days):
	"""Rows of the statistics ledger (optionally of the last DAYS days) that carry a base context; reviews are skipped."""
	rows = []
	try:
		with open(os.path.join(STATE, "session-stats.jsonl"), encoding="utf-8", errors="replace") as f:
			for l in f:
				try:
					r = json.loads(l)
				except ValueError:
					continue
				if isinstance(r, dict) and r.get("base_context") and r.get("kind") not in ("review", "archive_rollup"):
					rows.append(r)
	except OSError:
		return []
	if days:
		cut = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - days * 86400))
		rows = [r for r in rows if r.get("start", "") >= cut]
	return rows


def _load_hints(paths, rows, per):
	"""Hints for start-load, each with its number: a file over 2000 tokens, a line present in two loaded files, a loaded file that most agents read again."""
	texts = {p: open(p, encoding="utf-8", errors="replace").read() for p in paths}
	hints = []
	for p, t in texts.items():
		if len(t) // per > 2000:
			hints.append("large file: %s ~%d tokens" % (rel_repo_path(p), len(t) // per))
	where = {}
	for p, t in texts.items():
		for l in {x.strip() for x in t.splitlines() if len(x.strip()) >= 60}:
			where.setdefault(l, set()).add(p)
	dup = [l for l, ps in where.items() if len(ps) > 1]
	if dup:
		hints.append("text present twice: %d lines (~%d tokens) of 60+ chars appear in more than one loaded file, e.g. %r" % (
			len(dup), sum(len(l) for l in dup) // per, dup[0][:60]))
	ags = [r for r in rows if r.get("kind") != "session"]
	if len(ags) >= 3:
		for p in texts:
			rel = rel_repo_path(p).replace(os.sep, "/")
			n = sum(1 for r in ags if any(k.replace(os.sep, "/").startswith(rel) for k in (r.get("reread") or {})) or
			        any(t.get("tool") == "Read" and str(t.get("what", "")).replace(os.sep, "/").startswith(rel) for t in r.get("targets") or []))
			if n * 2 > len(ags):
				hints.append("loaded and read again: %s is read by %d of %d agents although it is in the start context" % (rel, n, len(ags)))
	return hints


def start_load_report(args):
	"""`start-load [--agents] [--days N]`: files loaded at start (start_load), the measured base context per provider/model from the
	statistics ledger, the unitemised rest, and hints backed by numbers. Changes nothing."""
	days = int(args[args.index("--days") + 1]) if "--days" in args and args.index("--days") + 1 < len(args) else 0
	import io
	saved, buf = sys.stdout, io.StringIO()
	sys.stdout = buf
	try:
		total = start_load()
	finally:
		sys.stdout = saved
	print(buf.getvalue().rstrip())
	cfg = CONFIG.get("start_load", {})
	per = int(cfg.get("token_chars", 4))
	rows = _load_rows(days)
	print("measured base context (first request of every transcript%s):" % (", last %d days" % days if days else ""))
	seen = set()
	groups = {}
	for r in rows:
		groups.setdefault(("session" if r.get("kind") == "session" else "agent", r.get("provider") or "?", r.get("model") or "?"), []).append(r)
		seen.add(r.get("provider") or "?")
	for (grp, prov, model), rs in sorted(groups.items()):
		if grp == "agent" and "--agents" not in args:
			continue
		vals = sorted(r["base_context"] for r in rs)
		print("  %-7s %-8s %-22s n=%-4d avg %6dk  median %6dk  min %6dk  max %6dk" % (
			grp, prov, model[:22], len(vals), sum(vals) // len(vals) // 1000, vals[len(vals) // 2] // 1000, vals[0] // 1000, vals[-1] // 1000))
	if "--agents" not in args and any(g[0] == "agent" for g in groups):
		print("  (agents hidden: add --agents)")
	for prov in P.iter_providers():
		if prov.TRANSCRIPT_FORMATS and prov.NAME not in seen:
			print("  %s: not available (no recorded transcript with a base context; run master.py stats backfill)" % (prov.LABEL or prov.NAME))
	ses = [r["base_context"] for r in rows if r.get("kind") == "session"]
	if ses:
		rest = sum(ses) // len(ses) - total // per
		print("  rest: host tools, system prompt, MCP servers (not itemised): ~%d tokens (average session base context minus the file estimate)" % max(rest, 0))
	tot_in = sum(r.get("total_in", 0) for r in rows)
	if tot_in:
		print("  base context x requests = %.0f%% of all input tokens" % (100.0 * sum(r["base_context"] * r.get("requests", 0) for r in rows) / tot_in))
	paths, seen_p = [], set()
	for f in P.instruction_files():
		_start_imports(os.path.join(REPO, f), seen_p, paths)
	for f in [HANDOVER, CONFIG.get("hard_rules_file", "docs/hard-rules.md")] + list(cfg.get("files", [])):
		_start_imports(os.path.join(REPO, f), seen_p, paths)
	for h in _load_hints(paths, rows, per):
		print("hint: " + h)


def start_load_line():
	"""Print one line with the estimated start load in tokens (best effort)."""
	try:
		cfg = CONFIG.get("start_load", {})
		saved = sys.stdout
		import io
		sys.stdout = io.StringIO()
		try:
			total = start_load()
		finally:
			sys.stdout = saved
		print(f"start load: ~{total // int(cfg.get('token_chars', 4))} tokens in files loaded at session start -> master.py start-load")
	except Exception:
		pass


def proc_wait(pids):
	"""Block until one of the processes ends (default: all live registered ones); print which.
	9.9.0: start it with Bash run_in_background and timeout 7200000 (the harness stops a background command at its default 30 min limit).
	A SIGTERM (e.g. that limit) prints a re-arm hint and exits 143."""
	def _stopped(signum, frame):
		"""SIGTERM handler: print the re-arm hint and exit with 143."""
		print("proc-wait stopped by a signal while work may still be running: re-arm: start proc-wait again "
		      "(Bash run_in_background, timeout 7200000)")
		sys.stdout.flush()
		os._exit(143)
	try:
		signal.signal(signal.SIGTERM, _stopped)
	except Exception:
		pass
	while True:
		sync_status_done()
		cutoff = time.time() - 6 * 3600	# an agent closed through its status file is announced once, also when another command noticed the end first
		newly = [e for e in read_procs() if e.get("kind") == "agent" and e.get("done_by") == "status file" and not e.get("announced")
		         and not e.get("archived") and (not pids or e["pid"] in pids) and (_epoch(e.get("ended")) or 0) >= cutoff]
		if newly:
			with open(GUARD, "a+") as g:
				lock_ex(g)
				cur = read_procs()
				for c in cur:
					if any(c.get("agent") == e.get("agent") and c.get("added") == e.get("added") for e in newly):
						c["announced"] = time.strftime("%Y-%m-%d %H:%M:%S")
				write_procs(cur)
			for e in newly:
				print(f"AGENT {e['agent']} DONE (status file) ({e.get('owner')}): {e['what']} | {e.get('final')}")
				print(f"    -> read status file {e['status']}; master.py agent-done {e['agent']} --tokens N --model M --kind K")
				plugin_event("proc_end", kind="agent", pid=e.get("pid"), agent=e.get("agent"), owner=e.get("owner"), what=e.get("what"),
				             state="DONE", status=e.get("status"), final=e.get("final"), status_path=e.get("status"))
			return
		procs = read_procs()
		watch = [e for e in procs if (not pids or e["pid"] in pids) and not e.get("ended") and not e.get("archived")
		         and not (e.get("handoff_seen") and e["handoff_seen"] == _status_mtime(e))]	# each handoff is announced once
		ended = [e for e in watch if (agent_state(e) != "RUNNING" if e.get("kind") == "agent" else not proc_alive(e))]
		if pids and not watch:
			ended = [{"pid": p, "what": "(unregistered)", "owner": "?"} for p in pids if not alive(p)]
		if ended or (not watch and not (pids and any(alive(p) for p in pids))):	# a live unregistered pid is waited for
			with open(GUARD, "a+") as g:
				lock_ex(g)
				cur = read_procs()
				for e in cur:
					if e.get("kind") != "agent" and not e.get("ended") and not proc_alive(e):
						e["ended"] = time.strftime("%Y-%m-%d %H:%M:%S")
					elif e.get("kind") == "agent" and any(o.get("agent") == e.get("agent") for o in ended) and agent_state(e) == "HANDOFF":
						e["handoff_seen"] = _status_mtime(e)
				write_procs(cur)
			for e in cur:
				if e.get("kind") == "agent" and not e.get("ended") and agent_state(e) == "ORPHANED":
					finish_agent(e.get("agent"), "orphaned")
			for e in ended:
				if e.get("kind") == "agent":
					print(f"AGENT {e['agent']} {agent_state(e)} ({e.get('owner')}): {e['what']}"
					      f"{' -> start a FRESH agent from its status file' if agent_state(e) == 'ORPHANED' else handoff_hint(e) if agent_state(e) == 'HANDOFF' else ''}")
				else:
					print(f"ENDED pid {e['pid']} ({e.get('owner')}): {e['what']}")
				for l in tail(e.get("log"), 5) if e.get("log") else []:
					print(f"    log| {l}")
				if e.get("status"):
					print(f"    -> read status file {e['status']}")
				ag = e.get("kind") == "agent"
				plugin_event("proc_end", kind="agent" if ag else "proc", pid=e.get("pid"), agent=e.get("agent"), owner=e.get("owner"),
				             what=e.get("what"), state=agent_state(e) if ag else "ENDED", status=e.get("status"), log=e.get("log"),
				             status_path=e.get("status"), log_path=e.get("log"))
			if not watch:
				print("nothing to watch (register processes/agents first, then start proc-wait again: re-arm)")
			return
		time.sleep(30)


_INBOX_WARNED = set()
ANSWER_REMINDER_REPEAT_SECONDS = 6 * 60 * 60


def read_inbox():
	"""Posts (one JSON object per line) + the ack cursor. 10.8.1: a corrupt line (interrupted post) becomes a placeholder post with a
	one-time warning, so post numbers and the cursor stay aligned and inbox/claim/archive-state keep working."""
	posts = []
	sf = PC.state_files()
	for i, p, raw in sf.read_jsonl(INBOX, sf.is_object, errors="replace"):
		if p is None:
			l = raw.decode("utf-8", "replace")
			if i not in _INBOX_WARNED:
				_INBOX_WARNED.add(i)
				print("WARNING: inbox line %d is not a valid post (kept as a placeholder): %s" % (i, l[:60]), file=sys.stderr)
			p = {"ts": "", "from": "?", "pid": None, "text": "(unreadable post, inbox line %d)" % i, "corrupt": True, "raw": l[:2000]}
		if PROJECTS:
			p.setdefault("project_id", "home")
		posts.append(p)
	try:
		with _open_retry(CURSOR) as f:
			cur = int(f.read().strip() or 0)
	except Exception:
		cur = 0
	return posts, cur


FILE_LOCKS = os.path.join(STATE, "file-locks.json")


def _norm_lock_path(p):
	"""Normalize a path for the file-lock table: repo-relative with forward slashes inside the repo, absolute otherwise."""
	p = PC.posix_path(p)
	if PROJECTS:
		p = os.path.realpath(os.path.join(PROJECTS.folder(PROJECTS.current()), p))
	ap = p if os.path.isabs(p) or re.match(r"^[A-Za-z]:/", p) else os.path.join(REPO, p)
	ap = os.path.normpath(ap)
	if _under(ap, REPO):
		return PC.posix_path(rel_repo_path(ap))
	return PC.posix_path(ap)


def read_file_locks(prune=True):
	"""10.5.0: advisory file claim leases {rel_path: {owner, pid, since}}. Prunes dead PIDs."""
	locks = _read_state_json(FILE_LOCKS, dict)	# 10.8.1: corrupt -> backup + warning; failed read -> writes refused
	if PROJECTS:
		for v in locks.values():
			v.setdefault("project_id", "home")
	if prune and locks:
		gone = {p for p in {v.get("pid") for v in locks.values()} if p and owner_state({"pid": p}) == "dead"}	# one lookup per process
		live = {k: v for k, v in locks.items() if v.get("pid") not in gone}
		if len(live) != len(locks):
			def _prune():
				"""Drop the dead entries from the file-lock registry (runs under the lease)."""
				cur = read_file_locks(prune=False)
				write_file_locks({k: v for k, v in cur.items() if k in live or v != locks.get(k)})
			try:
				_with_file_locks_lease(_prune)
			except OSError:	# busy or not writable: the next read drops the entries
				pass
		return live
	return locks


def write_file_locks(locks):
	"""Atomically write the file-lock table."""
	_write_state_json(FILE_LOCKS, locks)	# 10.8.1: fsync + replace_retry; refused after a failed read


def lock_files(owner, paths, session_id=None):
	"""Claim the file locks for PATHS on behalf of OWNER; exits when the session process is unknown."""
	me = session_pid()	# the lookups of this process need no lease
	if not me:	# 10.8.1: a claim held by the short-lived calling shell is pruned at the next read and would protect nothing
		sys.exit("lock-files: cannot find this session's agent process (no supported agent ancestor); set SESSION_MASTER_PID to the "
		         "long-lived session process and retry")
	sid = session_id or P.env_session_ids(me, provider=session_provider()).get("session_id") or ""
	return _with_file_locks_lease(_lock_files_locked, owner, paths, me, sid)


def _lock_files_locked(owner, paths, me, sid):
	"""Record advisory file claims for OWNER on PATHS (session process ME, session id SID or ""); the caller holds the file-lock lease.

	Exits when another live holder already claims one of the paths.
	"""
	locks = read_file_locks(prune=True)
	conflicts = []
	for raw_p in paths:
		rp = _norm_lock_path(raw_p)
		cur = locks.get(rp)
		same_holder = cur and cur.get("owner") == owner and (not sid or cur.get("session_id") == sid)
		if cur and not same_holder:
			if cur.get("owner") != owner or (sid and cur.get("session_id") and cur["session_id"] != sid) or (cur.get("pid") and cur.get("pid") != me):
				conflicts.append(f"{rp} (held by {cur.get('owner')} pid {cur.get('pid')})")
	if conflicts:
		sys.exit("file lock conflict: " + "; ".join(conflicts))
	now_s = time.strftime("%Y-%m-%d %H:%M:%S")
	for raw_p in paths:
		rp = _norm_lock_path(raw_p)
		rec = {"owner": owner, "pid": me, "since": now_s, "project_id": (PROJECTS.of(rp) if PROJECTS and os.path.isabs(rp) else None) or "home"}
		if sid:
			rec["session_id"] = sid
		locks[rp] = rec
	write_file_locks(locks)
	print(f"locked {len(paths)} file(s) for {owner}")


def _unlock_files_locked(owner, paths=None, quiet=False):
	"""Remove the file locks of OWNER (all, or the given PATHS); runs under the file-lock lease."""
	locks = read_file_locks(prune=True)
	if not locks:
		if not quiet:
			print("no file locks")
		return
	targets = {_norm_lock_path(p) for p in paths} if paths else None
	removed = 0
	for rp in list(locks.keys()):
		if PROJECTS and PROJECTS.selected and not paths and locks[rp].get("project_id", "home") != PROJECTS.selected:
			continue
		if locks[rp].get("owner") == owner and (targets is None or rp in targets):
			locks.pop(rp, None)
			removed += 1
	write_file_locks(locks)
	if not quiet:
		print(f"unlocked {removed} file(s) for {owner}")


_FILE_LOCKS_HELD = [0]


def _with_file_locks_lease(fn, *a, **k):
	"""10.8.0: the file-claim registry is read-modify-write: serialize it across processes with a heartbeat lease (re-entrant in-process)."""
	if _FILE_LOCKS_HELD[0] > 0:
		return fn(*a, **k)
	with lease(FILE_LOCKS + ".lease", 15, "file-locks", timeout=60 if LOCK_WAIT is None else LOCK_WAIT):
		_FILE_LOCKS_HELD[0] += 1
		try:
			return fn(*a, **k)
		finally:
			_FILE_LOCKS_HELD[0] -= 1


def unlock_files(owner, paths=None, quiet=False):
	"""Release the file locks of OWNER (all, or the given PATHS)."""
	return _with_file_locks_lease(_unlock_files_locked, owner, paths, quiet)


def file_locks_list():
	"""Print the active file locks."""
	locks = read_file_locks(prune=True)
	if not locks:
		print("no active file locks")
		return
	for rp, info in sorted(locks.items()):
		tag = "[" + info.get("project_id", "home") + "] " if PROJECTS else ""
		print(f"{tag}{rp}  owner={info.get('owner')}  pid={info.get('pid')}  since={info.get('since')}")


def post(sender, text, to=None, quiet=False, project_id=None, answer_id=None):
	"""Append a post from SENDER (optionally addressed TO a session) to the inbox and print the follow-up hint; return its number.

	The hint names the master to message, or says the poster is the master (nothing to forward). QUIET suppresses the hint."""
	os.makedirs(os.path.dirname(INBOX), exist_ok=True)
	entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": sender, "pid": session_pid(), "text": text}
	entry["project_id"] = project_id or ((PROJECTS.selected or agent_project(sender) or PROJECTS.current()) if PROJECTS else "home")
	ft = current_fence_token()
	if ft > 0:
		entry["fence"] = ft
	if to:
		entry["to"] = to
	if answer_id:
		entry["answer_id"] = answer_id
	with open(GUARD, "a+") as g:
		lock_ex(g)
		PC.state_files().append_jsonl(INBOX, [entry], ensure_ascii=False)	# a cut last line (writer killed mid-append) does not swallow this post
		with open(INBOX, "rb") as cf:	# bytes: one invalid UTF-8 byte must not fail the post after it is stored
			n = cf.read().count(b"\n")
	try:
		lock = live_lock()
	except OSError:	# the post is stored: a busy lock must not make the caller post it again
		lock = read_lock()
	if not quiet:
		target = to or (lock_label(lock) if lock else "NONE")
		if not to and lock and lock.get("pid") and lock.get("pid") == entry["pid"]:	# the poster IS the master: nobody to forward to
			print(f"posted #{n}; you are the master: the post waits in the inbox for older or other sessions (`master.py inbox`)")
		else:
			print(f"posted #{n}" + (f" (to {to})" if to else "") + f"; now message the same text to: {target}")
	plugin_event("inbox_post", n=n, sender=sender, text=text, master=(lock or {}).get("name"), inbox_path=INBOX)	# 10.1.0
	return n


def _inbox_own(e, lock, me=-1):
	"""T80: a post written by the current master itself (its own name, from the master's own process) is never 'unread' for it.
	Other senders (dashboard, task-loop, agents) stay visible even when they share the session pid. ME = session_pid() when the caller has it already (-1 = look it up)."""
	if not lock or not lock.get("name") or e.get("from") != lock["name"] or e.get("pid") != lock.get("pid"):
		return False
	return lock.get("pid") == (session_pid() if me == -1 else me) and owner_state(lock) == "alive"	# process lookups last


def inbox_collapse(unread, full=False, lock=None):
	"""T80: (own posts skipped, display lines). Repetitive posts (same text apart from task numbers, from the same sender) fold into one line."""
	me = -1 if full or not unread else session_pid()	# one process lookup for all posts
	own = [] if full else [i for i, e in unread if _inbox_own(e, lock, me)]
	rest = [(i, e) for i, e in unread if i not in own]
	groups = {}
	for i, e in rest:
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")), e.get("project_id", "home"))
		groups.setdefault(key, []).append((i, e))
	lines, done = [], set()
	for i, e in rest:
		key = (e.get("from"), e.get("to"), re.sub(r"\bT\d+\b", "Tn", e.get("text", "")), e.get("project_id", "home"))
		g = groups[key]
		tag = "[" + key[3] + "] " if PROJECTS else ""
		if full or len(g) < 3:
			to_tag = f" [to {e['to']}]" if e.get("to") else ""
			lines.append(f"{tag}#{i} {e['ts']} {e['from']}{to_tag}: {e['text']}")
		elif key not in done:
			done.add(key)
			ids = ",".join(re.findall(r"\bT\d+\b", " ".join(x["text"] for _, x in g))[:12])
			lines.append(f"{tag}#{g[0][0]}-#{g[-1][0]} {g[-1][1]['ts']} {e['from']}: \"{key[2][:80]}\" x{len(g)}" + (f" ({ids}{',...' if len(g) > 12 else ''})" if ids else ""))
	return len(own), lines


def inbox(recipient=None, full=False):
	"""Print the unread inbox posts (optionally only those for RECIPIENT; FULL shows whole texts)."""
	posts, cur = read_inbox()
	unread = list(enumerate(posts[cur:], cur + 1))
	if recipient:
		unread = [(i, e) for i, e in unread if e.get("to") == recipient]
	own, lines = inbox_collapse(unread, full, read_lock())
	if not lines:
		print(f"inbox empty ({len(posts)} handled)" + (f" for {recipient}" if recipient else "") + (f"; {own} own post(s) skipped" if own else ""))
		return
	for l in lines:
		print(l)
	if own:
		print(f"({own} own post(s) skipped; inbox --full shows all)")
	print(msg("inbox_act", n=len(posts)))


def ack(n):
	"""Advance the inbox read cursor to post number `n` (never backwards, never past the last post); master only."""
	os.makedirs(os.path.dirname(GUARD), exist_ok=True)
	me = session_pid()
	with open(GUARD, "a+") as g:
		lock_ex(g)
		owner = master_blocks(me, locked=True)
		if owner:
			sys.exit(f"BLOCKED (master lock): inbox ack is master-only. Master is {owner}.")
		posts, cur = read_inbox()
		n = max(cur, min(n, len(posts)))
		P.write_atomic(CURSOR, str(n))	# 10.8.1: fsync + replace_retry
	print(f"handled up to #{n}; unread {len(posts) - n}")


def status():
	"""Print who the master is, its state and the older live sessions."""
	lock = read_lock()
	if not lock:
		print("no master lock")
		return
	state = owner_state(lock)
	label = {"alive": "ALIVE", "dead": "DEAD (lock void)", "unknown": "UNKNOWN (verify host access)"}[state]
	print(f"master: {lock_label(lock)} pid {lock.get('pid')} since {lock.get('since')} {label} fence #{lock.get('fence_token', 0)}")
	for p in lock.get("previous", []):
		print(f"older: {lock_label(p)} pid {p['pid']} {owner_state(p)}")
	me = session_pid()
	verified = state == "alive" and me == lock.get("pid") and not _owner_mismatch(lock, me)
	print(f"this session pid {me}: {'MASTER' if verified else 'not master'}")
	_submod("maintenance").hook_warning_line()
	if state == "alive":
		warning = _submod("maintenance").master_model_warning(lock)
		if warning:
			print("WARNING: " + warning)
	other = _submod("machine_runs").other_masters_line()
	if other:
		print(other)
	if isinstance(CONFIG.get("task_loop"), dict) and "recurring" in CONFIG["task_loop"]:
		for line in _submod("recurring_nudges").status_lines():
			print(line)


REPO = PROJECT


def rel_repo_path(path):
	"""10.8.1: PATH relative to the repo for messages, with forward slashes; the absolute path when it is on another drive (Windows relpath raises ValueError)."""
	try:
		return PC.posix_path(os.path.relpath(path, REPO))
	except ValueError:
		return os.path.abspath(path)


def _under(path, root):
	"""True when PATH is ROOT or inside it (case/separator normalised)."""
	a, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(root))
	return PC.path_under(a, b)


def kit_project(path):
	"""Nearest folder at or above PATH that has its own kit (`session-master-kit/master.py`), or None."""
	path, last = os.path.normpath(path), None
	while path != last:
		if os.path.isfile(os.path.join(path, "session-master-kit", "master.py")):
			return path
		path, last = os.path.dirname(path), path
	return None


def _in_nested_project(path):
	"""True when PATH lies in a folder below the repo that has its own kit (a worktree or another project inside this one)."""
	other = kit_project(path)
	return bool(other) and _under(other, REPO) and not _under(REPO, other)


def repo_sessions():
	"""Live agent sessions (Claude, Gemini/Antigravity, GPT/Codex) working in this repo: [(age_seconds, pid)], youngest first. A session
	in a nested project with its own kit belongs to that project."""
	found = []
	for r in proc_rows():
		if not is_agent_session_cmd(r["cmd"]):
			continue
		cwd = proc_cwd(r["pid"])
		if (cwd and _under(cwd, REPO) and not _in_nested_project(cwd)) or P.cmd_mentions_repo(r["cmd"], REPO):
			found.append((r["age"], r["pid"]))
	return sorted(found)


def live_lock(locked=False, record=True):
	"""The live master lock; with no live master, ELECT the youngest repo session and record it.

	RECORD=False only names the session that would be elected (nothing is written: no lock, no fence counter)."""
	lock = read_lock()
	if lock and owner_state(lock) != "dead":
		return lock
	def _elect():
		"""Elect the youngest repo session as master when the lock is missing or dead; returns the lock (runs under the guard)."""
		lk = read_lock()
		if lk and owner_state(lk) != "dead":
			return lk
		sessions = repo_sessions()
		if not sessions:
			return None
		pid = sessions[0][1]
		start = proc_start_time(pid)
		if not start or start == "0":
			return {"name": "unverified election candidate", "pid": None}
		if not record:
			return {"name": None, "pid": pid, "lstart": start, "elected": True, "previous": [], "dead": []}
		dead = [{"name": lk.get("name"), "pid": lk.get("pid"), "since": lk.get("since")}] if lk and lk.get("pid") else []
		try:
			fence = _next_fence_token(lk)
		except OSError:	# an unreadable fence file: ownership stays unknown, nothing is written
			return {"name": "unverified election candidate", "pid": None}
		lk = {"name": None, "pid": pid, "lstart": start, "fence_token": fence, "since": time.strftime("%Y-%m-%d %H:%M:%S"), "elected": True,
		      "previous": [p for p in (lk or {}).get("previous", []) if owner_state(p) in ("alive", "unknown") and p.get("pid") != pid],
		      "dead": dead}
		write_lock(lk)
		return lk
	if locked or not record:
		return _elect()
	os.makedirs(os.path.dirname(LOCK), exist_ok=True)
	with open(GUARD, "a+") as g:
		lock_ex(g)
		return _elect()


def lock_label(lock):
	"""Display name of the lock owner (an unnamed elected session is labelled by pid)."""
	return lock.get("name") or f"UNNAMED pid {lock['pid']} (elected youngest session; it must run `claim NAME`)"


def master_blocks(me, session_id=None, fence_token=None, locked=False):
	"""Return the master's label if a live master other than `me` exists, or if session_id/fence_token is stale."""
	lock = read_lock()
	state = owner_state(lock)
	if state in ("none", "dead"):
		lock = live_lock(locked=locked)
		state = owner_state(lock)
	if not lock:
		token = fence_token if fence_token is not None else os.environ.get("SESSION_MASTER_FENCE_TOKEN")
		if token is not None and str(token).strip():
			return "stale fence (no live master, claim before writing)"
		return None
	if lock_unreadable(lock):	# 10.8.1: name the fix instead of a dead end
		return ("UNKNOWN (master lock %s is unreadable; the master session runs `master.py claim NAME` to move it aside and "
		        "write a new lock)" % LOCK)
	if state != "alive":
		return "UNKNOWN (cannot verify master process, retry with host process access)"
	return _owner_mismatch(lock, me, session_id, fence_token)


def _owner_mismatch(lock, me, session_id=None, fence_token=None):
	"""Apply the same identity and fence checks to status and protected writes."""
	cur_fence = lock.get("fence_token")
	raw_ft = fence_token if fence_token is not None else os.environ.get("SESSION_MASTER_FENCE_TOKEN")
	if raw_ft is not None and str(raw_ft).strip() != "" and cur_fence is not None:
		try:
			if int(raw_ft) != int(cur_fence):
				return f"{lock_label(lock)} (stale fence #{raw_ft}, current #{cur_fence})"
		except (TypeError, ValueError):
			return f"{lock_label(lock)} (invalid fence token {raw_ft!r}, current #{cur_fence})"
	sid = session_id or os.environ.get("SESSION_MASTER_SESSION_ID")
	fork_sid, thread = P.env_fork_ids(lock.get("provider"))	# hosts whose forks share one session id (Provider.fork_ids)
	sid = sid or fork_sid
	if thread and lock.get("thread_id") and thread != lock["thread_id"]:
		return f"{lock_label(lock)} (thread mismatch; fence #{cur_fence or 0})"
	if sid and lock.get("session_id") and str(sid) != str(lock["session_id"]):
		return f"{lock_label(lock)} (session_id mismatch; fence #{cur_fence or 0})"
	if lock["pid"] != me:
		return lock_label(lock)
	return None


