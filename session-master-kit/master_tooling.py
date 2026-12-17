"""Session tooling of master.py (after-demo queue, briefs, ledger commands, caffeine, tooling_main dispatch); run inside its namespace by master._include."""
# per-project settings of the v5 tooling region below; override in session-master-kit/session-master-config.json under "tooling" (see INSTRUCTIONS.md)
TOOLING = {
	"busy": [],	# processes that mean "a demo/dev server/long run is open": [{"exe": "java", "regex": "...", "game": true}, {"exe": "bash|sh", "arg": 1, "regex": "run-demos[.]sh$"}]
	"template": KIT_REL + "/templates/brief-template.md",	# 10.0.0: default = the kit folder's templates/
	"handover_template": KIT_REL + "/templates/handover-template.md",	# 10.0.0: named in the HANDOVER TOO BIG line
	"briefs_dir": KIT_REL + "/briefs",	# 9.4.0 brief files; 10.0.0 default = <kit folder>/briefs
	"brief_write": True,	# 10.0.0: False = `brief` prints the skeleton instead of writing briefs_dir/JOB.md
	"status_dir": "docs/agent-status",
	"questions_file": "docs/open-questions.md",
	"tasks_file": "docs/open-tasks.md",
	"skip_dirs": [],	# top-level folders never looked into (procs "recent:", handover-age), e.g. ["backup", "assets"]
	"watchdog_minutes": None,	# watchdog (None = task_loop stall_seconds): a RUNNING agent with a status file quiet for this long (or none this long after registration) is announced
	"watchdog_live_minutes": 60,	# watchdog: quiet limit while the agent shows live signs (running processes, recently changed work files)
	"max_load": 12,	# 9.3.0: brief/agent-add WARN when the 1-minute load is higher (no load average on Windows: skipped)
	"max_heavy_agents": 0,	# brief/agent-add WARN at this count only when explicitly set
	"agent_cache_dir": None,	# 9.6.0: folder with one work folder per agent job (keep-list shows which exist), e.g. "~/.cache/myproj/agents"
	"keep_days": 14,	# 9.6.0: keep-list reads status files changed in the last N days
	"close_scan_days": 14,	# 9.6.0: claim/status-all offer close-status for status files changed in the last N days
	"code_exts": None,	# 9.6.0: source extensions that make an agent a code agent (None = common languages)
	"build_check": None,	# 9.6.0: argv whose exit 1 = build stale, e.g. ["python3", "-I", "session-master-kit/build-stale.py", "--src", "src", "--out", "build"]
	"build_cmd": None,	# 9.6.0: how to compile, shown in the "compile now" hint
	"pitfalls": [
		"PITFALL: source edits go through the Edit tool (keeps line endings and exact bytes); scripted rewrites (python/sed) only for byte-safe data files: an inline rewrite can silently damage source code.",
		"PITFALL: never wait for a process with `pgrep -f PATTERN` inside a `bash -c`/zsh command line: the waiting shell matches itself. Wait on a PID, or ask the master for `master.py after-demo`.",
		"Never open a visible window or demo; only the master shows things to the user.",
		"Never build into the shared output folder; only into your own.",
		"Prompts, rules and tools live in the repo, never only in ~/.cache, scratchpad or agent folders; new rules go into the matching docs HOW TO.",
		"Report exactly the 6 lines below (details in the status file); leave no processes running; tell the master which long processes you registered (master.py proc-add).",
	],
}
TOOLING.update(CONFIG.get("tooling", {}))
HANDOVER_TEMPLATE = TOOLING.get("handover_template") or KIT_REL + "/templates/handover-template.md"


# ==== session tooling v5 (GENERIC region; generic region of the session-master kit) ====
# after-demo queue, open-questions file, brief skeleton. Per-project settings come from the dict TOOLING defined above this region.
STATE_DIR = os.path.dirname(PROCS)
AFTER_Q = os.path.join(STATE_DIR, "after-demo-queue.json")
AFTER_SEQ = os.path.join(STATE_DIR, "after-demo.seq")
AFTER_LOG = os.path.join(STATE_DIR, "after-demo.log")
AFTER_DONE = os.path.join(STATE_DIR, "after-demo-done.jsonl")
AFTER_WATCH_LOCK = os.path.join(STATE_DIR, "after-demo-watcher.lock")
AFTER_WATCH_PID = os.path.join(STATE_DIR, "after-demo-watcher.pid.json")	# {"pid", "lstart"} of the watcher that holds the lock


def _read_json(path, default):
	"""Return the parsed JSON of `path`, or `default` when the file is missing or invalid."""
	try:
		with _open_retry(path) as f:	# 10.8.1: retried on Windows sharing violations
			return json.load(f)
	except Exception:
		return default


def _write_json(path, data):
	"""Atomically write `data` as indented JSON; a damaged old file is backed up first, an unreadable one is not overwritten (OSError)."""
	PC.state_files().write_json(path, data, indent=1, ensure_ascii=False)


BUSY_RULES = json.loads(os.environ["AFTER_DEMO_BUSY"]) if os.environ.get("AFTER_DEMO_BUSY") else TOOLING.get("busy", [])	# env: tests only


def own_folders(extra=()):
	"""Folders whose processes belong to this project: the project, its state folder, the work-folder root of its agents, its working
	copies (copies.json) and EXTRA."""
	try:
		copies = [e.get("path") for e in _submod("copies").read_registry().values() if isinstance(e, dict)]
	except Exception:
		copies = []
	registered = [r["folder"] for k, r in PROJECTS.rows.items() if k != "home"] if PROJECTS else []
	return [f for f in [REPO, STATE, _work_root()] + registered + copies + list(extra) if isinstance(f, str) and f]


def busy_matches(games_only=False):
	"""Live processes that mean 'a demo is open' (TOOLING['busy']: {exe, regex, arg?, scope?}). Matched HERE on parsed `ps` output, never by a
	pgrep pattern inside a shell command line: such a pattern matches the waiting shell itself (the pattern deadlocks). A process that
	belongs to another project (PC.row_in_folders is False) counts only for a rule with "scope": "machine"."""
	found, folders = [], None
	flags = PC.regex_flags()
	for r in proc_rows():
		if r["pid"] == os.getpid() or not r["cmd"]:
			continue
		toks = cmd_tokens(r["cmd"])
		if not toks:
			continue
		exe = exe_name(r["cmd"])
		for b in BUSY_RULES:
			if (games_only and not b.get("game")) or not re.fullmatch(b.get("exe", ".*"), exe, flags):
				continue
			arg = b.get("arg")
			text = " ".join(toks[1:]) if arg is None else (toks[arg] if len(toks) > arg else "")
			if not re.search(b["regex"], text):
				continue
			if b.get("scope") != "machine":
				folders = folders or own_folders()
				if PC.row_in_folders(r, folders) is False:
					continue
			found.append((r["pid"], r["cmd"][:110]))
			break
	return found


def _log(msg):
	"""Append a timestamped line to the after-demo log."""
	with open(AFTER_LOG, "a") as f:
		f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")


def _watcher_running():
	"""True when the after-demo watcher process holds its lock and the process it recorded (pid + start time) is alive; a probe of
	another command that holds the lock for a moment does not count."""
	fd = open(AFTER_WATCH_LOCK, "a+")
	try:
		if lock_try(fd):
			lock_un(fd)
			return False
	finally:
		fd.close()
	rec = _read_json(AFTER_WATCH_PID, {})
	return isinstance(rec, dict) and bool(rec.get("pid")) and proc_alive(rec)


def after_demo_add(cmd, pid=None, owner="master"):
	"""Queue CMD to run when the open demo (or the given PID) is gone, and start the detached watcher."""
	os.makedirs(STATE_DIR, exist_ok=True)
	if pid is not None and not alive(pid):
		sys.exit(f"pid {pid} is not running")
	with open(GUARD, "a+") as g:
		lock_ex(g)
		q = _read_json(AFTER_Q, [])
		try:
			last = int(open(AFTER_SEQ).read().strip() or 0)
		except Exception:
			last = 0
		sf = PC.state_files()
		ids = [x.get("id") for x in q if isinstance(x, dict)] + [r.get("id") for _, r, _ in sf.read_jsonl(AFTER_DONE, sf.is_object, errors="replace") if r]
		seq = max([last] + [i for i in ids if isinstance(i, int)]) + 1	# above every id in use, also when the counter file is damaged
		sf.write_file(AFTER_SEQ, str(seq))
		q.append({"id": seq, "cmd": cmd, "cwd": os.getcwd(), "pid": pid, "lstart": proc_start_time(pid) if pid else None,
		          "from": owner, "added": time.strftime("%Y-%m-%d %H:%M:%S")})
		_write_json(AFTER_Q, q)
		pos = len(q)
	spawned = None
	if not _watcher_running():
		# 9.3.0 (kit gap 4): DETACHED (new session, parent = init, own log), so it outlives the session that queued it; registered as
		# detached -> `claim` adopts it like other detached processes
		spawned = spawn_detached([sys.executable, "-I", os.path.abspath(__file__), "after-demo-watch"], AFTER_LOG)
		time.sleep(0.5)
		try:
			proc_add(owner, spawned, "after-demo queue watcher (runs queued commands when the open demo closes)", log=AFTER_LOG, detached=True)
		except SystemExit:
			pass
	wait = f"pid {pid} ends" if pid else "no demo is open (" + ("a demo is open now" if busy_matches() else "none open now: starts at once") + ")"
	print(f"queued #{seq} (position {pos}): {cmd!r}; runs when {wait}; log {AFTER_LOG}; watcher {'started DETACHED pid ' + str(spawned) if spawned else 'already running'}")
	plugin_event("after_demo_queued", id=seq, command=cmd, pid=pid, owner=owner, position=pos, log_path=AFTER_LOG,
	             queue_path=AFTER_Q)	# 10.1.0
	return seq


def after_demo_watch():
	"""Detached watcher: runs queued commands in order. Head entry waits for its PID, else for 'no demo open' for 2 polls in a row.
	No time limit. Ends when the queue is empty (the next `after-demo` starts a new one)."""
	poll = float(os.environ.get("AFTER_DEMO_POLL", "3"))
	wait = float("inf")	# detached, nobody waits for it: a busy lock must not end it with commands left in the queue
	wfd = open(AFTER_WATCH_LOCK, "a+")
	for _ in range(10):
		if lock_try(wfd):
			break
		time.sleep(0.3)
	else:
		return
	_write_json(AFTER_WATCH_PID, {"pid": os.getpid(), "lstart": proc_start_time(os.getpid())})
	_log(f"watcher pid {os.getpid()} started")
	while True:
		with open(GUARD, "a+") as g:
			lock_ex(g, wait)
			q = _read_json(AFTER_Q, [])
			if not q:
				lock_un(wfd)	# released under the guard: an add that comes later starts a new watcher
				wfd.close()
				_log("queue empty, watcher ends")
				return
			e = q[0]
		if e.get("pid"):
			while proc_alive(e):	# 10.8.1: same pid + same start time, TZ-independent
				time.sleep(poll)
		else:
			quiet = 0
			while quiet < 2:
				quiet = 0 if busy_matches() else quiet + 1
				time.sleep(poll)
		with open(GUARD, "a+") as g:
			lock_ex(g, wait)
			q = _read_json(AFTER_Q, [])
			cur = next((x for x in q if x["id"] == e["id"]), None)
			if cur is None:	# cleared while it waited
				_log(f"#{e['id']} cancelled (removed from the queue), not run")
				continue
			if cur.get("started"):	# a watcher that died while running it already started it
				_log(f"#{e['id']} was started by an earlier watcher, not run again")
				_write_json(AFTER_Q, [x for x in q if x["id"] != e["id"]])
				continue
			cur["started"] = time.strftime("%Y-%m-%d %H:%M:%S")
			_write_json(AFTER_Q, q)
		_log(f"#{e['id']} start: {e['cmd']}")
		cwd = e["cwd"] if os.path.isdir(e.get("cwd", "")) else REPO
		with open(AFTER_LOG, "a") as lf:
			rc = run_shell(e["cmd"], cwd, lf)
		_log(f"#{e['id']} finished rc={rc}")
		with open(GUARD, "a+") as g:
			lock_ex(g, wait)
			q = [x for x in _read_json(AFTER_Q, []) if x["id"] != e["id"]]
			_write_json(AFTER_Q, q)
			PC.state_files().append_jsonl(AFTER_DONE, [{"id": e["id"], "cmd": e["cmd"], "rc": rc, "finished": time.strftime("%Y-%m-%d %H:%M:%S")}])
		plugin_event("after_demo_done", id=e["id"], command=e["cmd"], rc=rc, owner=e.get("from"), log_path=AFTER_LOG,
		             done_path=AFTER_DONE)	# 10.1.0 (in the detached watcher process)


def after_demo_list():
	"""Print the watcher state, the queue and the last log lines."""
	q = _read_json(AFTER_Q, [])
	print(f"watcher: {'RUNNING' if _watcher_running() else 'not running'}; demo open now: {'YES ' + str(busy_matches()[:2]) if busy_matches() else 'no'}")
	for e in q:
		print(f"#{e['id']} (added {e['added']}, from {e['from']}) waits for {'pid ' + str(e['pid']) if e.get('pid') else 'no demo open'}: {e['cmd']}")
	if not q:
		print("queue empty")
	for l in tail(AFTER_LOG, 4):
		print(f"    log| {l}")


def after_demo_clear():
	"""Empty the after-demo queue."""
	with open(GUARD, "a+") as g:
		lock_ex(g)
		n = len(_read_json(AFTER_Q, []))
		_write_json(AFTER_Q, [])
	print(f"cleared {n} queued command(s) (a command already running continues)")


# ---- brief skeleton (briefs are generated from the template by a script) ----
def _norm(s):
	"""Lower-case alphanumerics of S (fuzzy name comparison)."""
	return re.sub(r"[^a-z0-9]", "", s.lower())


def briefs_dir():
	"""tooling.briefs_dir (relative to the project), default <kit folder>/briefs (10.0.0; was tools/session-master/briefs)."""
	return TOOLING.get("briefs_dir") or KIT_REL + "/briefs"


def _brief_tasks(job, tasks):
	"""Resolve explicit task numbers or a task-prefixed job and return its label and open tasks."""
	prefix = re.match(r"(?i)(?:t[0-9]+(?:-|$))+", job)
	named = [int(n) for n in re.findall(r"[Tt]([0-9]+)", prefix[0])] if prefix else []
	if re.fullmatch(r"[0-9]+", job):
		named = [int(job)]
	label = job[prefix.end():] if prefix else ("" if named else job)
	selected = list(dict.fromkeys(tasks or named))
	if named and not set(named).issubset(selected):
		sys.exit("Job task prefix disagrees with --task. Supply a label or matching task numbers.")
	if selected:
		ledger = _submod("ledger")
		opened = ledger.t_load()[1]
		for n in selected:
			ledger.t_find(n, opened)
	return label, selected


def _task_job(label, tasks):
	"""Use only allocated task IDs as the job's numeric prefix."""
	return "-".join([*(f"t{n}" for n in tasks), *([label] if label else [])])


def _brief_provider(provider, tasks):
	"""Return the target provider of a brief (PROVIDER, else the session's); exit when it is unknown or may not run one of TASKS."""
	# Resolve relative tiers in the target provider, independent of the master session's model.
	provider = provider or session_provider() or P.env_provider_hint() or (read_lock() or {}).get("provider") or P.DEFAULT_PROVIDER
	if provider not in P.PROVIDERS:
		sys.exit("Unknown provider: " + str(provider))
	for n in tasks or ():	# a task bound to one provider (t-set --only-provider) is briefed only for that provider, and only while it is usable
		ok, why = _submod("ledger").task_provider_check(n, provider)
		if not ok:
			sys.exit(why)
	return provider


def _brief_rule_kinds(kind):
	"""Master and design briefs read the full rules when these roles have no rule tags."""
	if kind is None:
		return None
	rules = _submod("hard_rules")
	if kind.lower() in ("master", "design") and kind.lower() not in rules.known_kinds():
		return None
	if kind.lower() == "text" and "text" not in rules.known_kinds() and "story" in rules.known_kinds():
		kind = "story"
	return rules.parse_kinds(kind)


LOW_INSTRUCTIONS = []	# lines quoting the low-reserve instructions of the providers below their floor (set by _recommend_brief)


def _recommend_brief(provider, model, tasks, kind, previous=None):
	"""Select a provider and model within task bindings, tier constraints and cached quota, with evidence for the first kind."""
	kind = (kind or "").lower().split(",")[0] or (task_category(tasks) if tasks else None)
	protected = kind in ("design", "master")
	request = model or ("top" if protected else "mid")
	if provider:
		provider = _brief_provider(provider, tasks)
		if not protected:
			return provider, request
	master = session_provider() or P.env_provider_hint() or (read_lock() or {}).get("provider") or P.DEFAULT_PROVIDER
	settings = P.saved_settings(STATE, CONFIG)
	pq = _submod("provider_quota")
	notes = []
	order, quotas = ([provider], {}) if provider else pq.cached_order(STATE, CONFIG, settings, master, kind=kind, notes=notes)
	LOW_INSTRUCTIONS[:] = [n for n in notes if "low-reserve instructions: " in n]
	for note in notes:
		print(f"# master.py brief: {note}" + (f"; next eligible: {order[0]}" if order and ("reserved" in note or "below" in note and "low-reserve" not in note) else ""), file=sys.stderr)
	tiers = P.model_tiers(CONFIG, settings)
	if not provider and model and model not in ("top", "deep", "mid", "light"):
		target = P.infer_provider_from_model(model)
		if target:
			order = [p for p in order if p == target or model in tiers[p].values()]
	if tasks:
		only = _submod("ledger").task_only_providers()
		order = [p for p in order if all(not only.get(n) or only[n] == p for n in tasks)]
	if protected and request not in ("top", "deep"):
		order = [p for p in order if P.premium_tier(request, p, tiers)]
		if not order:
			sys.exit("master and design jobs require a top or deep model")
	if protected or request in ("top", "deep"):
		rules = settings.get("provider_rules") or {}
		order = [p for p in order if (rules.get(p) or {}).get("complexity", P.provider(p).DEFAULT_RULE.get("complexity"))
		         in ("high", "very_high")]
	if not order:
		sys.exit("brief: no eligible provider with quota remaining for this job" + "".join(f"\n  {n}" for n in notes))
	if provider:
		return provider, request
	feedback = _submod("model_feedback")
	project = ((PROJECTS.selected or "home") if PROJECTS else None)
	table, label = feedback.project_table(kind, project) if kind else ([], "")
	rows = feedback.supported(table)
	best = None
	for p in order:
		if quotas.get(p, {}).get("status") == "unknown" and p not in P.LOCAL_PROVIDERS and quotas.get(order[0], {}).get("status") == "ok":
			continue
		for row in rows:
			if row["provider"] != p or (best and best["quality"] >= row["quality"]):
				continue
			candidate = row["model"]
			if model or protected:
				if candidate != tiers[p].get(request, request):
					continue
			elif P.premium_tier(candidate, p, tiers) or candidate == tiers[p]["light"]:
				continue
			best = row
	p = best["provider"] if best else order[0]
	chosen = best["model"] if best and not model and not protected else request
	if previous and previous[0] == p and not model:
		chosen = previous[1]
		best = next((r for r in rows if r["provider"] == p and r["model"] == chosen), None)
	evidence = label if label and not best else "too few runs"
	if best:
		mix = ", ".join(f"{n} {key}" for key, n in best["counts"].items())
		evidence = f"{kind} quality {best['quality']:.0%} over {best['judged']} judged runs ({mix})" + (f", {label}" if label else "")
	print(f"# master.py brief: recommend {p} / {tiers[p].get(chosen, chosen)} by quality then quota "
	      f"({evidence}, {pq.quota_label(p, quotas)})", file=sys.stderr)
	return _brief_provider(p, tasks), chosen


def _brief_model(job, model, provider, reason, tasks, register, effort=None, *, record=True):
	"""Return (model, text of the MODEL line, effort) for MODEL; a top or deep tier needs REASON and, with REGISTER, TASKS
	in the ledger, where the reason is recorded."""
	settings = P.saved_settings(STATE, CONFIG)
	tiers = P.model_tiers(CONFIG, settings)
	requested = model.strip().lower() or "mid"
	model = P.resolve_model_tier(requested if requested in tiers[provider] else model, provider, CONFIG, settings)
	try:
		effort = (P.model_tier_efforts(CONFIG, settings).get(provider, {}).get(requested, "") if effort is None
		          else P.validate_effort(provider, model, effort))
	except ValueError as exc:
		sys.exit(str(exc))
	tier = requested if requested in ("top", "deep") else P.premium_tier(model, provider, tiers)
	if tier:
		reason = " ".join((reason or "").split())
		if not 20 <= len(reason) <= 500:
			sys.exit("--model fable needs --fable-reason or --model-reason (20–500 characters)" if P.family_tier(model) == "deep" else
			         "Top and deep sub-agents need --model-reason (20–500 characters)")
		if register and not tasks:
			sys.exit("Top and deep sub-agents need --task N[,N] for the justification")
		if register:
			# Check the whole group before writing. Use normal master-fenced ledger writes.
			ledger = _submod("ledger")
			known = {ev.get("id") for ev in ledger.ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "add"}
			if any(n not in known for n in tasks):
				sys.exit("Each top or deep sub-agent task must exist in the task ledger")
			if record:
				ledger_append([{"kind": "t", "event": "model_reason", "id": n, "agent": job, "provider": provider,
				                "model": model, "tier": tier, "reason": reason} for n in tasks])
	return model, f"{model} (reason: {reason})" if tier else model, effort


BRIEF_MODEL_LINE = re.compile(r"(?m)^[^\w\r\n]*(?:\d+\.[ \t]*)?[^\w\r\n]*MODEL:[ \t]*([A-Za-z0-9][^\r\n]*)\r?$")
BRIEF_EFFORT_LINE = re.compile(r"(?m)^[ \t]*EFFORT: ([a-z0-9_-]+)\.")
TEXT_KINDS = {"story", "text", "docs"}
TEXT_BRIEF = """<Project> repo <absolute path>.
0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file.
   Status file: docs/agent-status/<job>-<yyyymmdd>.md. Log milestones there and finish with STATUS: DONE or STATUS: FAILED plus the reason.
   WORK DIR: <work directory>
   Then read: the writing guide for the files in scope.
1. MODEL: <mid | light | top | deep>
2. TASK
<task details>
3. CHECKS
   Read the changed text in context and verify it follows the task and the writing guide. Run the text checks called for by the task.
7. REPORT: Six lines headed DONE, CHECKS, JUDGEMENT CALLS, RULES, QUESTIONS and COST. List the changed files and checks run in the status file."""


def _text_brief_tasks(ledger, tasks, label):
	"""Use the linked tasks' text and amendments as the compact brief's scope."""
	if not tasks:
		return label.replace("-", " ")
	opened = ledger.t_load()[1]
	details = []
	for n in tasks:
		entry = ledger.t_find(n, opened)
		title = entry.splitlines()[0][4:]
		body = ledger._question_text(entry, "Task")
		details.append("\n".join([title, body if body != title.partition(" | ")[2] else "",
		                         *re.findall(r"(?m)^- " + ledger.AMEND_KEY + r": (.*(?:\n[ \t].*)*)", entry)]).strip())
	return "\n\n".join(details)


def _brief_effort_text(text, provider, model, effort):
	"""Add the launch instruction immediately after the model line for a non-Auto effort."""
	if not effort:
		return text
	prov = P.provider(provider)
	if provider == "claude":
		instruction = f"Set the Agent tool's `effort` field to `{effort}`."
	else:
		args = " ".join(PC.quote_arg(arg) for arg in prov.effort_args(model, effort))
		cli = prov.EFFORT_CLI or prov.SUBAGENT_CLI or prov.BINS[0]
		instruction = f"Use `{args}` with `{cli}`."
	return BRIEF_MODEL_LINE.sub(lambda line: line[0] + f"\n   EFFORT: {effort}. {instruction}", text, count=1)


def _brief_context_text(text, provider, model, limit):
	"""Put the effective context limit and handoff instructions in the brief."""
	cap, _ = P.agent_limits(CONFIG, provider, model, P.saved_settings(STATE, CONFIG), limit.get("tokens"))
	if P.safe_int(os.environ.get("CONTEXT_CAP_TOKENS"), 0) > 0:
		reason = "environment override"
	else:
		reason = limit["reason"] if limit else "configured default"
	line = f"   CONTEXT: {cap:,} tokens ({reason})."
	if P.BRIEF_CONTEXT_LINE.search(text):
		return P.BRIEF_CONTEXT_LINE.sub(lambda m: line + ("\r" if m[0].endswith("\r") else ""), text, count=1)
	handoff = ("   At your context limit, finish if only a few steps remain. Otherwise record finished steps, changed files, open steps "
	           "with the next command, and running processes. End the status file with `STATUS: HANDOFF` for `master.py brief JOB --continue`.")
	legacy = re.compile(r"(?m)^([ \t]*CONTEXT:) above ~?200(?:k|000) tokens[^\n]*")
	if legacy.search(text):
		return legacy.sub(lambda m: line + "\n   At your context limit" + m[0][m[0].find(" tokens") + len(" tokens"):], text, count=1)
	model_line = BRIEF_MODEL_LINE.search(text)
	if not model_line:
		return line + "\n" + handoff + "\n" + text
	effort_line = re.match(r"\n[ \t]*EFFORT: [^\n]+", text[model_line.end():])
	pos = model_line.end() + (effort_line.end() if effort_line else 0)
	return text[:pos] + "\n" + line + "\n" + handoff + text[pos:]


def _brief_run_context(text, provider, model, registered):
	"""Resolve the final prompt and registry assignment with the actual launch model."""
	named = P.BRIEF_CONTEXT_LINE.search(text)
	limit = P.brief_context_limit(text) if named and named[2] != "environment override" else registered or {}
	return (_brief_context_text(text, provider, model, limit) if named or limit else text), limit


CONTINUE_BRIEF = """You continue the job {job} in the project {repo}. An earlier agent stopped before the end ({state}); its work stays as it is.
0. RULES: Read {rules} first (whole) and write `Hard rules read: {rules}` as a new line in the status file.
1. Read the status file whole. Status file: {status}. Append to it, never overwrite it: one dated line per milestone.
2. Read the original brief: {original}. Its goal, checks, limits and report format are valid for you too.
3. Check the state before the first edit: the changed files the status file lists exist with the changes; every process it lists is
   finished, or yours to watch or stop.
4. Do NOT redo the steps the status file lists as done. Continue with "Open steps", in their order.
   After the first focused reads, save an early draft of the next deliverable or findings before reading broadly.
5. WORK DIR: {work_dir}
   COPY (the project copy the earlier agent edited): {copy}
   TASKS: {tasks}
6. When you finish: the report in the original brief's format; the LAST line of the status file is `STATUS: DONE` (or
   `STATUS: FAILED <why>`; `STATUS: HANDOFF` when you reach the context limit yourself).
7. MODEL: {model}
"""


BRIEF_COPY_LINE = re.compile(r"(?m)^[ \t]*(?:[-*] )?COPY(?: \([^\n)]*\))?:[ \t]*([^\n]+)", re.I)


def _brief_copy_text(job, path, source=None):
	"""Give the agent the edit path and the master the merge command."""
	return (f"   COPY: {path}\n"
	        + (f"   COPY SOURCE: {source}\n" if source else "")
	        + "   Make all project edits in the copy. Git is read-only for agents.\n"
	        + f"   Resolve the rules, brief and status paths from {REPO}. The master merges there with `master.py merge-copies {job}`.")


def _brief_make_copy(job, wdir, source, default, max_bytes, retry, locked=False):
	"""Create or reuse the registered copy before saving the brief or task."""
	copies = _submod("copies")
	try:
		if not locked:
			os.makedirs(STATE, exist_ok=True)
			with open(GUARD, "a+") as guard:
				lock_ex(guard)
				return _brief_make_copy(job, wdir, source, default, max_bytes, retry, locked=True)
		reg = copies.read_registry()
		known = (reg.get(job) or {}).get("path")
		if known and os.path.isdir(known):
			info = copies.copy_info(job, reg)
			if source and not copies._same(source, info.get("source")):
				sys.exit(f"brief {job}: the existing copy was made from {info.get('source')}, requested {source}")
			return info["path"], info["source"]
		source = source or default
		dest = os.path.join(wdir, "copy")
		exclude = (_work_root(), wdir)
		if max_bytes is not None and copies.size_above(source, dest, max_bytes, exclude):
			command = " ".join(PC.quote_arg(a) for a in [*retry, "--copy", source])
			sys.exit(f"brief {job}: automatic copy exceeds {max_bytes} bytes; run explicitly: "
			         f"master.py brief {command}")
		if copies.make_copy(job, source, dest, exclude=exclude, locked=True):
			sys.exit(1)
		return dest, source
	except (OSError, copies.MergeStop) as ex:
		sys.exit(f"brief {job}: copy failed ({ex})")


def brief_continue(job, model=None, owner=None, register=True, tasks=None, provider=None, reason=None, write=None, kind=None, effort=None, context_limit=None):
	"""Write the short brief of the agent that continues JOB after `STATUS: HANDOFF` (also FAILED, PARTIAL, or the owner session is gone).

	Job name, status file, work folder, copy and tasks stay the same. The brief goes to briefs_dir/JOB-continue[-N].md (WRITE: to that
	file; tooling.brief_write false: printed only). MODEL: else the MODEL line of the original brief, else `mid`. KIND: else the kinds
	of the original brief. With REGISTER the successor replaces the registry entry and a line in the status file ends the handoff state.
	"""
	check_job_name(job)
	context = _submod("agent_context")
	manual = context.manual_limit(context_limit)
	old = next((e for e in reversed(read_procs()) if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))), {})
	if PROJECTS and write and PROJECTS.of(write) not in (None, "home"):
		sys.exit("brief file inside added project")
	job = old.get("agent") or job
	status = old.get("status") or PC.posix_path(os.path.join(TOOLING.get("status_dir", "docs/agent-status"), job + ".md"))
	spath = status_abspath(status)
	if not os.path.isfile(spath):
		sys.exit(f"brief {job} --continue: no status file {status}: nothing to continue (use `brief {job}`)")
	final = status_final(status) or ""
	if final.startswith("STATUS: DONE"):
		sys.exit(f"brief {job} --continue: the status file ends with `STATUS: DONE`; for follow-up work use `brief NEWJOB --continues {job}`")
	state = agent_state(old) if old else "HANDOFF" if status_handoff(status) else "not registered"
	if state == "RUNNING" and not old.get("archived"):
		sys.exit(f"brief {job} --continue: the agent is still RUNNING; wait for `STATUS: HANDOFF` in {status}, or stop it and use "
		         f"`archive {job} --force --keep-dir` first")
	bdir = os.path.join(REPO, briefs_dir())
	wdir = old.get("work_dir") if os.path.isdir(old.get("work_dir") or "") else make_work_dir(job)
	paths = [os.path.join(bdir, job + ".md"), os.path.join(REPO, "tools", job, "brief.md")]
	if wdir:
		paths.insert(0, os.path.join(wdir, "brief.md"))
	if old.get("brief_path"):
		paths.insert(0, old["brief_path"])
	original = next((p for p in paths if os.path.isfile(p)), None)
	first = ""
	if original:
		with open(original, encoding="utf-8", errors="replace") as f:
			first = f.read()
	wpath = os.path.abspath(os.path.expanduser(write)) if write else os.path.join(bdir, job + "-continue.md")
	if write and os.path.exists(wpath):
		sys.exit(f"--write {write}: file exists, not overwritten (nothing written, nothing registered)")
	n = 1
	while os.path.exists(wpath):
		n += 1
		wpath = os.path.join(bdir, "%s-continue-%d.md" % (job, n))
	kind = kind or next(iter(re.findall(r"rules --kind ([a-z,]+)", first)), None) or old.get("job_kind")
	kinds = _brief_rule_kinds(kind)
	tasks = list(tasks or old.get("tasks") or [])
	key = project_for_tasks(tasks, old.get("project_id"))
	line = BRIEF_MODEL_LINE.search(first)
	original_model = line.group(1).split()[0] if line else None
	source = old.get("provider") or P.infer_provider_from_model(original_model)
	provider, request = _recommend_brief(provider, model, tasks, kind, (source, original_model) if original_model else None)
	if model or not line or (source and source != provider):
		model, display, effort = _brief_model(job, request, provider, reason, tasks, register, effort)
	else:
		model = original_model
		display = line.group(1).strip()
		prior = BRIEF_EFFORT_LINE.search(first)
		try:
			effort = P.validate_effort(provider, model, effort if effort is not None else old.get("brief_effort", prior[1] if prior else ""))
		except ValueError as exc:
			sys.exit(str(exc))
	rules = _submod("hard_rules").rules_file()
	if key != "home":
		rules = os.path.join(REPO, rules)
		status = spath
	copies = _submod("copies")
	copy = (copies.read_registry().get(job) or {})
	copy_path = copy.get("path")
	text = CONTINUE_BRIEF.format(
		job=job, repo=PROJECTS.folder(key) if PROJECTS else REPO, state=final or state, rules=rules, status=status, model=display,
		original=(original if key != "home" else rel_repo_path(original)) if original else "<path of the original brief>", work_dir=wdir or "none",
		copy=copy_path or "none (work in the project as the original brief says)",
		tasks=", ".join("T%d" % t for t in tasks) or "none linked")
	if copy_path:
		text = BRIEF_COPY_LINE.sub(lambda _m: _brief_copy_text(job, copy_path, copy.get("source")), text, count=1)
	text = _brief_effort_text(text, provider, model, effort)
	limit = context.choose(provider, model, tasks, kind, manual, old.get("context_limit") or P.brief_context_limit(first))
	text = _brief_context_text(text, provider, model, limit)
	if kinds:
		text = _submod("hard_rules").brief_text(text, kinds)
	if key != "home":
		text = PROJECTS.instructions(key) + text
	if not write and not TOOLING.get("brief_write", True):
		print(text)
		where = "printed above"
	else:
		os.makedirs(os.path.dirname(wpath), exist_ok=True)
		with open(wpath, "w", encoding="utf-8") as f:
			f.write(text)
		where = write or rel_repo_path(wpath)
		print(f"# master.py brief: brief of the successor written to {where}")
	if not original:
		print(f"# master.py brief: no original brief of {job} found: fill its path in point 2", file=sys.stderr)
	if not register:
		return
	if old.get("agent_id"):	# file claims the stopped agent made under its own id would block the successor
		unlock_files(old["agent_id"], quiet=True)
	owner = owner or (read_lock() or {}).get("name") or "master"
	load_warnings(skip_agent=job)
	agent_add(owner, job, f"continue {job} (registered by master.py brief, model {display.split(' ')[0]})", status, quiet=True, tasks=tasks,
	          work_dir=wdir, fresh=True, provider=provider, model=model, effort=effort, job_kind=(kind or "").split(",")[0] or None,
	          context_limit=limit)
	with open(spath, "rb") as f:
		data = f.read()
	nl = "\r\n" if b"\r\n" in data else "\n"
	with open(spath, "a", encoding="utf-8", newline="") as f:
		f.write((nl if data and not data.endswith(b"\n") else "") + "- %s successor briefed: %s%s" % (time.strftime("%Y-%m-%d %H:%M"), where, nl))
	print(f"# master.py brief: registered agent {job} (owner {owner}, status file {status}): start a fresh agent with this brief now", file=sys.stderr)


def brief(job, model=None, board=None, owner=None, register=True, continues=None, tasks=None, provider=None, reason=None, repo=None, register_only=False, write=None, work_dir=None, no_work_dir=False, kind=None, effort=None, context_limit=None, copy=None, retry=None):
	"""Create the brief skeleton for the sub-agent `job` from the brief template and, with `register`, register the agent.

	The model tier is resolved for the target provider; top and deep tiers require `reason` and linked `tasks`, which are
	recorded in the ledger. The template is filled with the job name, date, model, earlier status files (`continues` first),
	configured pitfalls and, for another project (`repo`), its paths. The skeleton is written to the briefs directory (an existing
	brief is printed, not overwritten) and the agent is added to the process registry.
	With `register_only` nothing is written or printed except one line; with `write` (a file path) the skeleton goes to that file
	(refused when it exists) instead of the briefs directory. With `kind` (`code` or `code,test`) the rules line names
	`master.py rules --kind` instead of the whole hard-rules file. A registered brief takes its job number from an open task,
	allocating a task for a new label when no number was given.
	"""
	check_job_name(job)
	retry = retry or [job]
	context = _submod("agent_context")
	manual = context.manual_limit(context_limit)
	label, tasks = _brief_tasks(job, tasks)
	key = project_for_tasks(tasks) if PROJECTS else "home"
	if PROJECTS and write and PROJECTS.of(write) not in (None, "home"):
		sys.exit("brief file inside added project")
	if PROJECTS and key != "home":
		if repo and PROJECTS.of(repo) != key:
			sys.exit("--repo conflicts with task project " + key)
		repo = repo or PROJECTS.folder(key)
	# every exit that depends only on the arguments comes before the first side effect (work folder, ledger event, registry)
	if write and not register_only and os.path.exists(os.path.abspath(os.path.expanduser(write))):
		sys.exit(f"--write {write}: file exists, not overwritten (nothing written, nothing registered)")
	if repo and not os.path.isdir(os.path.abspath(os.path.expanduser(repo))):
		sys.exit(f"--repo {os.path.abspath(os.path.expanduser(repo))}: no such folder")
	prior_statuses = []
	for c in [x for x in (continues or "").split(",") if x]:
		cp = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"), c if c.endswith(".md") else c + ".md")
		if not os.path.exists(cp):
			sys.exit(f"--continues {c}: no status file {rel_repo_path(cp)}")
		prior_statuses.append(rel_repo_path(cp))
	kinds = _brief_rule_kinds(kind)
	ledger = _submod("ledger")
	project = key if PROJECTS else None
	if register and not tasks:
		existing = ledger._brief_task_number(ledger.t_load()[1], label, ledger._project_arg(project))
		if existing is not None:
			tasks = [existing]
	if tasks:
		job = _task_job(label, tasks)
	category = task_category(tasks) if kind is None and tasks else None
	if category in TEXT_KINDS:
		kinds = _brief_rule_kinds(category)
		kind = category
	compact = bool(kinds and TEXT_KINDS.issuperset(kinds))
	provider, model = _recommend_brief(provider, model, tasks, kinds[0] if kinds else kind)
	tpl_path = os.path.join(REPO, TOOLING.get("template") or KIT_REL + "/templates/brief-template.md")
	if compact:
		template = TEXT_BRIEF
	else:
		with open(tpl_path, encoding="utf-8") as f:
			m = re.search(r"(?s)```\n(.*?)\n```", f.read())
		if not m:
			sys.exit(f"no ``` block in {tpl_path}")
		template = m[1]
	brief_config = CONFIG.get("brief")
	brief_config = brief_config if isinstance(brief_config, dict) else {}
	auto_kinds = brief_config.get("auto_copy_kinds") or []
	auto_copy = (copy is None and isinstance(auto_kinds, list) and not (register_only or no_work_dir) and
	             any(k in auto_kinds for k in (kinds or [kind or category]) if k))
	make_copy = bool(copy or auto_copy)
	if make_copy and (register_only or no_work_dir):
		sys.exit("--copy needs a brief and a work folder; remove --register-only or --no-work-dir")
	max_bytes = brief_config.get("auto_copy_max_bytes", 2 << 30) if auto_copy else None
	if auto_copy and (type(max_bytes) is not int or max_bytes < 0):
		sys.exit("brief.auto_copy_max_bytes must be a non-negative integer")
	requested_model = model
	model, display, effort = _brief_model(job, model, provider, reason, tasks, register, effort, record=not make_copy)
	wdir, copy_paths = None, None

	def prepare_copy(name, locked=False):
		"""Use the final job name for both the work folder and the copy registry."""
		nonlocal wdir, copy_paths
		copies = _submod("copies")
		if not copies.JOB_NAME.fullmatch(name):
			sys.exit(f"brief: invalid copy job name {name!r}")
		previous = _submod("agent_messages")._entry(name) or {}
		fallback = os.path.join(STATE, "agents", name) if not _work_root() else None
		try:
			wdir = make_work_dir(name, work_dir or previous.get("work_dir") or fallback)
		except OSError as ex:
			sys.exit(f"brief {name}: cannot create work folder ({ex})")
		requested = copies._abs(copy) if isinstance(copy, str) else None
		default = copies.default_source(os.path.abspath(os.path.expanduser(repo)) if repo else None)
		copy_paths = _brief_make_copy(name, wdir, requested, default, max_bytes, retry, locked=locked)

	if register and not tasks:
		before_add = (lambda n: prepare_copy(_task_job(label, [n]), locked=True)) if make_copy else None
		tasks = [ledger.t_add(label, label, source="brief", category=kinds[0] if kinds else None, project=project, reuse_brief=True,
		                      before_add=before_add)]
		job = _task_job(label, tasks)
		_brief_provider(provider, tasks)
	elif make_copy:
		prepare_copy(job)
		if register:
			_brief_model(job, requested_model, provider, reason, tasks, True, effort)
	if not make_copy:
		wdir = make_work_dir(job, work_dir, no_work_dir)
	rules = _submod("hard_rules").rules_file()
	b = template.replace("docs/hard-rules.md", rules)
	if compact:
		b = b.replace("<work directory>", wdir or "none")
		if not repo:
			b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(REPO)} repo {REPO}.")
			b = b.replace("Status file: docs/agent-status/", f"Status file: {TOOLING['status_dir'].rstrip('/')}/", 1)
	if re.search(r"-\d{8}$", job):	# job already dated: no doubled date in the status file name
		b = b.replace("<job>-<yyyymmdd>", job)
	b = b.replace("<job>", job).replace("<yyyymmdd>", time.strftime("%Y%m%d"))
	if wdir:
		b = re.sub(r"<absolute path of [^\n<>]*(?:<[^\n<>]*>[^\n<>]*)*?/agents/" + re.escape(job) + ">", lambda _m: wdir, b)
		print(f"# master.py brief: work dir {wdir}", file=sys.stderr)
	if kinds:
		b = _submod("hard_rules").brief_text(b, kinds, absolute=bool(repo))
	if repo:	# T80: brief for work in ANOTHER repo/worktree; status file, registry and hard rules stay in this (coordination) project
		repo = os.path.abspath(os.path.expanduser(repo))
		if not os.path.isdir(repo):
			sys.exit(f"--repo {repo}: no such folder")
		scope = f"coordination project {REPO} holds the status file, registry and hard rules"
		b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(repo)} repo {repo} ({scope if copy_paths else 'work ONLY there; ' + scope}).")
		b = b.replace(f"Read {rules} first", f"Read {os.path.join(REPO, rules)} first", 1)
		b = b.replace("Status file: docs/agent-status/", f"Status file: {os.path.join(REPO, TOOLING.get('status_dir', 'docs/agent-status'))}/", 1)
	if copy_paths:
		b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(REPO)} repo {REPO}.")
		block = _brief_copy_text(job, *copy_paths)
		work_line = re.search(r"(?m)^[ \t]*(?:6\. ENV: )?WORK DIR\b", b)
		if work_line:
			b = b[:work_line.start()] + block + "\n" + b[work_line.start():]
		else:
			b += "\n\n" + block
	b = re.sub(r"<(?:top \| sonnet \| haiku(?: \| fable)?|mid \| light \| top \| deep)>", lambda _m: display, b)
	b = _brief_effort_text(b, provider, model, effort)
	limit = context.choose(provider, model, tasks, kinds[0] if kinds else kind, manual)
	b = _brief_context_text(b, provider, model, limit)
	# earlier status files of this job / board
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	toks = {_norm(job), _norm(job.split("-")[0])} | ({_norm(board)} if board and not compact else set())
	toks = {t for t in toks if len(t) >= 4}
	files = sorted((p for p in glob.glob(os.path.join(sdir, "*.md")) if any(t in _norm(os.path.basename(p)) for t in toks)),
	               key=os.path.getmtime, reverse=True)[:3 if compact else 15]
	# --continues JOB puts that job's status file first (a plain name match can rank an unrelated job above it)
	for c in reversed([x for x in (continues or "").split(",") if x]):
		cp = os.path.join(sdir, c if c.endswith(".md") else c + ".md")
		if not os.path.exists(cp):
			sys.exit(f"--continues {c}: no status file {rel_repo_path(cp)}")
		files = [cp] + [p for p in files if os.path.normpath(p) != os.path.normpath(cp)]
	earlier = ("; earlier status files of this job/board (newest first, read the newest 2-3): " +
	           ", ".join(rel_repo_path(p) for p in files)) if files else "; no earlier status file found for this job/board"
	if compact:
		earlier = "; earlier status files: " + ", ".join(rel_repo_path(p) for p in files) if files else ""
	b = re.sub(r"(?m)^(   Then read: .*)$", lambda mm: mm.group(1).rstrip().rstrip(".") + earlier + ".", b, count=1)
	if board and TOOLING.get("install_board_line"):
		b = re.sub(r"(?m)^5\. INSTALL:.*$", lambda mm: TOOLING["install_board_line"].format(board=board, job=job), b, count=1)
	pitfalls = CONFIG.get("tooling", {}).get("pitfalls", []) if compact else TOOLING.get("pitfalls", [])
	pit = [] if repo else list(pitfalls) + plugin_lines("pitfalls", job, model, None if compact else board, prefix=False)
	if pit:
		extra = "\n   PITFALLS (filled by master.py brief):\n" + "\n".join("   - " + p for p in pit) + "\n"
		b = re.sub(r"(?m)^7\. REPORT:", lambda mm: extra.lstrip("\n") + "\n7. REPORT:", b, count=1)
	if LOW_INSTRUCTIONS:
		extra = "   LOW-RESERVE INSTRUCTIONS (follow them):\n" + "\n".join("   - " + n for n in LOW_INSTRUCTIONS) + "\n"
		b = re.sub(r"(?m)^7\. REPORT:", lambda mm: extra + "\n7. REPORT:", b, count=1)
	if key != "home":
		b = PROJECTS.instructions(key) + b
	left = sorted(set(re.findall(r"<[^<>\n]{2,60}>", b)))
	if compact:
		b = b.replace("<task details>", _text_brief_tasks(ledger, tasks, label), 1)
		left.remove("<task details>")
	# write the skeleton to the briefs dir so the master only edits sections 1-4 in place; an existing brief is never overwritten
	bdir = os.path.join(REPO, briefs_dir())
	bpath = os.path.join(bdir, job + ".md")
	wpath = None
	if register_only:	# 10.10.0: register the job, no template output
		print(f"# master.py brief: registering {job} only (no brief written; placeholders in the template: {len(left)})")
	elif write:	# 10.10.0: --write FILE: the filled template goes to FILE; an existing file is never overwritten
		wpath = os.path.abspath(os.path.expanduser(write))
		os.makedirs(os.path.dirname(wpath), exist_ok=True)
		try:
			with open(wpath, "x", encoding="utf-8") as f:
				f.write(b + "\n")
		except FileExistsError:
			sys.exit(f"--write {write}: file exists, not overwritten")
		print(f"# master.py brief: skeleton written to {write}; placeholders left: {len(left)}")
	elif not TOOLING.get("brief_write", True):	# 10.0.0: tooling.brief_write false = print only (the master saves/edits it)
		print(b)
		print(f"\n# master.py brief: {msg('brief_fill')}; placeholders left: {len(left)}", file=sys.stderr)
	else:
		os.makedirs(bdir, exist_ok=True)
		try:
			with open(bpath, "x", encoding="utf-8") as f:
				f.write(b + "\n")
		except FileExistsError:
			print(b)
			print(f"\n# master.py brief: {rel_repo_path(bpath)} already exists: NOT overwritten (skeleton printed above)", file=sys.stderr)
		else:
			wpath = bpath
			print(f"# master.py brief: skeleton written to {rel_repo_path(bpath)}")
			plugin_event("brief_written", job=job, model=model, board=board or "", placeholders=len(left), brief_path=bpath)	# 10.1.0
		print(f"# master.py brief: {msg('brief_fill')} in that file; "
		      f"placeholders left: {len(left)} (`master.py brief-check {job}` before starting the agent)", file=sys.stderr)
	if not register:
		return
	# 9.3.0 (kit gap 1): register the agent now, so a forgotten agent-add cannot hide it (the Agent-tool hook later merges into this
	# entry through the same status file)
	r_named, r_any = _status_res()
	sm = r_named.search(b) or r_any.search(b)
	status = sm.group(1) if sm else PC.posix_path(os.path.join(TOOLING.get("status_dir", "docs/agent-status"), job + ".md"))
	owner = owner or (read_lock() or {}).get("name") or "master"
	load_warnings(skip_agent=job)
	try:
		agent_add(owner, job, f"brief {job} (registered by master.py brief, model {model})", status, quiet=True, tasks=tasks, work_dir=wdir,
		          job_kind=kinds[0] if kinds else kind, provider=provider, model=model, effort=effort,
		          brief_path=wpath, context_limit=limit, continues=prior_statuses)
		print(f"# master.py brief: registered agent {job} (owner {owner}, status file {status}"
		      + (", tasks " + ",".join("T%d" % n for n in tasks) if tasks else "") + f"); `agent-done {job}` when it finishes", file=sys.stderr)
	except Exception as ex:
		print(f"# master.py brief: could not register {job} ({ex}): run agent-add by hand", file=sys.stderr)


def _brief_check_warnings(text):
	"""Warn about missing copies and Git commands the agent guard rejects."""
	for match in BRIEF_COPY_LINE.finditer(text):
		path = match[1].strip().strip("`\"'")
		if path and path != "none" and not path.startswith("none (") and not os.path.isdir(os.path.join(REPO, os.path.expanduser(path))):
			print(f"warning: brief copy folder does not exist: {path}", file=sys.stderr)
	guard = _submod("git_guard")
	prohibited = re.compile(r"\b(?:never|do not|don't|must not|avoid|blocked|forbidden|prohibited)\b", re.I)
	command = re.compile(r"(?:^\s*(?:(?:[-*+$>]|\d+[.)])\s+)?|`|\b(?i:run|use|execute|then)\s+)(git(?:\.exe)?\s+[^`]+)")
	for n, line in enumerate(text.splitlines(), 1):
		for segment in re.split(r"&&|\|\||;\s+", line):
			for cmd in command.finditer(segment):
				if prohibited.search(segment[:cmd.start(1)]):
					continue
				try:
					args = PC.split_command(cmd[1])
				except ValueError:
					continue
				if not guard.allowed(args[1:]):
					print(f"warning: brief line {n} asks for Git blocked for agents: {cmd[1].strip()}", file=sys.stderr)


def brief_check(job, path=None):
	"""Read the selected brief and exit 1 if it is missing or still has template placeholders."""
	check_job_name(job)
	entry = _submod("agent_messages")._entry(job) or {}
	bpath = os.path.abspath(os.path.expanduser(path)) if path else entry.get("brief_path") or os.path.join(REPO, briefs_dir(), job + ".md")
	try:
		with open(bpath, encoding="utf-8-sig") as f:
			text = f.read()
	except (OSError, UnicodeError) as ex:
		sys.exit(f"cannot read brief {rel_repo_path(bpath)} ({ex}): run `master.py brief {job}` first or use --file FILE")
	_brief_check_warnings(text)
	# T80: only the skeleton's own tokens count (an email in angle brackets in a trailer line is not a placeholder)
	try:
		with open(os.path.join(REPO, TOOLING.get("template") or KIT_REL + "/templates/brief-template.md"), encoding="utf-8") as f:
			tpl = re.search(r"(?s)```\n(.*?)\n```", f.read())
		own = set(re.findall(r"<[^<>\n]{2,60}>", tpl[1] + TEXT_BRIEF + CONTINUE_BRIEF)) | {"<job>", "<yyyymmdd>"} if tpl else None
	except (OSError, UnicodeError):
		own = None
	left = sorted(t for t in set(re.findall(r"<[^<>\n]{2,60}>", text)) if own is None or t in own)
	if left:
		print(f"{rel_repo_path(bpath)}: {len(left)} placeholder(s) left: " + ", ".join(left[:10]))
		sys.exit(1)
	return bpath, text, entry


def brief_launch(job, path=None, provider=None):
	"""Check a ready brief, register its agent, and print the local launch hook's accepted Agent input as JSON."""
	bpath, text, entry = brief_check(job, path)
	_, tasks = _brief_tasks(job, entry.get("tasks"))
	provider = _brief_provider(provider or entry.get("provider"), tasks)
	line = BRIEF_MODEL_LINE.search(text)
	status = _status_res()[0].search(text)
	if not line or not status:
		sys.exit("brief-launch: the brief needs a MODEL line and a Status file line")
	requested, _, reason = line[1].strip().partition(" (reason: ")
	reason = reason[:-1] if reason.endswith(")") else reason
	hint = BRIEF_EFFORT_LINE.match(text, line.end() + 1)
	model, _, effort = _brief_model(job, requested, provider, reason, tasks, False, hint[1] if hint else None)
	text, limit = _brief_run_context(text, provider, model, entry.get("context_limit"))
	tiers = P.model_tiers(CONFIG, P.saved_settings(STATE, CONFIG))
	tier = _submod("context_tuning").model_tier(model, provider, tiers)
	description = " ".join([*(f"T{n}" for n in tasks), job])
	inp = dict(subagent_type="general-purpose", description=description, prompt=text, model=model)
	if effort and provider == "claude":
		inp["effort"] = effort
	try:
		result = subprocess.run([sys.executable, "-I", os.path.join(KIT_DIR, "agent-brief-hook.py")], cwd=REPO, timeout=30,
		                        input=json.dumps(dict(tool_name="Agent", hook_event_name="PreToolUse", tool_input=inp)),
		                        env=dict(os.environ, SESSION_MASTER_PROVIDER=provider), capture_output=True, **PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		sys.exit(f"brief-launch: launch hook could not run ({ex})")
	if result.returncode:
		sys.exit((result.stderr or result.stdout).strip() or f"brief-launch: launch hook exited {result.returncode}")
	registered = (entry.get("provider"), entry.get("brief_model"), entry.get("brief_effort"), entry.get("status"), entry.get("brief_path"))
	if registered != (provider, model, effort, status[1], bpath) or limit != (entry.get("context_limit") or {}) or (
		entry.get("done") or entry.get("archived") or status_final(status[1])
	):
		_brief_model(job, requested, provider, reason, tasks, True, effort)
		kind = re.search(r"master\.py[\"']? rules --kind ([\w-]+)", text)
		work = re.search(r"(?m)^[ \t]*(?:6\. ENV: |5\. )?WORK DIR:? ([^\n]+?)(?: \(full job name;[^\n]*)?$", text)
		owner = entry.get("owner") or (read_lock() or {}).get("name") or "master"
		agent_add(owner, job, f"brief-launch {description}", status[1], quiet=True, tasks=tasks, brief_path=bpath,
		          work_dir=work[1].strip() if work and work[1].strip() != "none" else None,
		          job_kind=kind[1] if kind else None, provider=provider, model=model, effort=effort, context_limit=limit)
	print(json.dumps(dict(job=job, brief=bpath, provider=provider, tier=tier, effort=effort, tool_input=inp), indent=2))


# ---- 9.6.0: keep-list, close-status, build hints, option questions with a default, context-cap check ----
_JOB_DATED = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*?-20\d{6}\b")


def _job_key(name):
	"""Job name without a trailing -YYYYMMDD (a cache folder `foo` and a status file `foo-20261208` are the same job)."""
	return re.sub(r"-20\d{6}$", "", os.path.basename(str(name)).rstrip("/"))


def _agent_cache_dir():
	"""Configured per-agent work-folder root (tooling.agent_cache_dir), or None."""
	d = TOOLING.get("agent_cache_dir")
	return os.path.expanduser(d) if d else None


def _work_root():
	"""Absolute work-folder root (tooling.agent_cache_dir; $VARS and ~ expanded, relative = from the project), or None."""
	d = TOOLING.get("agent_cache_dir")
	if not d:
		return None
	d = os.path.expanduser(os.path.expandvars(str(d)))
	return os.path.abspath(d if os.path.isabs(d) else os.path.join(REPO, d))


def check_job_name(job):
	"""Exit 2 when JOB is not a plain agent name (whitespace, leading "-", "/" or ".." are refused)."""
	if not job or re.search(r"\s", job) or job.startswith("-") or "/" in job or ".." in job:
		print(f"invalid job name {job!r}: no whitespace, no leading '-', no '/' and no '..'", file=sys.stderr)
		sys.exit(2)


def make_work_dir(job, override=None, skip=False):
	"""Create (mkdir -p) and return the absolute work folder of agent JOB: OVERRIDE, else <work root>/JOB; None when SKIP or when
	neither an override nor tooling.agent_cache_dir is set."""
	if skip:
		return None
	if override:
		d = os.path.abspath(os.path.expanduser(os.path.expandvars(override)))
	else:
		root = _work_root()
		if not root:
			return None
		if not job or job in (".", "..") or os.sep in job or "/" in job:
			sys.exit(f"work dir: job name {job!r} is not a plain folder name")
		d = os.path.join(root, job)
	if PROJECTS and PROJECTS.of(d) not in (None, "home"):
		sys.exit("work folder inside added project")
	os.makedirs(d, exist_ok=True)
	return d


def _dir_size_text(path, limit=200000):
	"""'N files, X MB' of a folder (scan stops after `limit` entries)."""
	n = size = 0
	for dp, _dn, fn in os.walk(path):
		for f in fn:
			n += 1
			try:
				size += os.lstat(os.path.join(dp, f)).st_size
			except OSError:
				pass
			if n >= limit:
				return f">{n} files, >{size / 1048576:.1f} MB"
	return f"{n} files, {size / 1048576:.1f} MB"


def remove_work_dir(path, root=None, job=None):
	"""Delete the agent work folder PATH when it is a real folder strictly inside the configured root (never the root, never through a
	symlink, never the root of the filesystem, the home, the project or the state folder). Returns the line to print.
	The caller holds GUARD. ROOT replaces the configured work root for project copies."""
	from contextlib import ExitStack

	copy_only = root is not None
	root = root or _work_root()
	if not root or not path:
		return f"work dir kept (no configured root): {path}"
	rr = os.path.realpath(root)
	rp = os.path.realpath(path)
	if os.path.islink(path) or os.path.abspath(path) != rp:
		return f"work dir kept (symlink): {path}"
	if not os.path.isdir(rp):
		return f"work dir already gone: {path}"
	if rp == rr or not rp.startswith(rr.rstrip(os.sep) + os.sep):
		return f"work dir kept (not strictly inside {root}): {path}"
	for prot in (os.path.expanduser("~"), REPO, STATE, os.sep):
		pp = os.path.realpath(prot)
		if rp == pp or pp.startswith(rp.rstrip(os.sep) + os.sep):
			return f"work dir kept (protected folder): {path}"
	text = _dir_size_text(rp)
	with ExitStack() as locks:
		try:
			saved = _submod("job_results").save(job or os.path.basename(rp), rp, locks, copy_only=copy_only)
		except Exception as ex:
			return f"work dir kept (results save failed: {ex}): {path}"
		try:
			shutil.rmtree(rp)
		except OSError as ex:
			return f"work dir kept (delete failed: {ex}): {path}\n{saved}"
	return f"work dir removed: {path} ({text})\n{saved}"


def keep_jobs(known_jobs=(), strict=False):
	"""9.6.0. Jobs whose work files must
	survive any cleanup -> {job: [reasons]}:
	  - every job named in an OPEN question of the questions file (dated names like foo-20261208, also inside paths; undated names of
	    known jobs = status files and agent cache folders, as whole words);
	  - every job whose status file (changed in the last TOOLING["keep_days"] days, default 14) says in its last 15 lines
	    TOOLING["keep_patterns"] (default: NOT installed / ready to install / waiting)."""
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	known = {os.path.splitext(os.path.basename(p))[0] for p in glob.glob(os.path.join(sdir, "*.md"))}
	known.update(known_jobs)
	cd = _agent_cache_dir()
	if cd and os.path.isdir(cd):
		known |= {n for n in os.listdir(cd) if os.path.isdir(os.path.join(cd, n))}
	keep = {}
	try:
		opn = q_load()[1]
		threads, author = _submod("ledger").conversations()
		opn.extend(block for n, block in author.items() if threads[n]["turn"] != "closed")
	except Exception:
		if strict:
			raise
		opn = []
	for e in opn:
		qn = "Q%d" % q_num(e)
		names = set(_JOB_DATED.findall(e))
		names |= {k for k in known if len(_job_key(k)) >= 8 and "-" in k and re.search(r"(?<![\w-])" + re.escape(k) + r"(?![\w-])", e)}
		for n in names:
			r = keep.setdefault(n, [])
			if "open " + qn not in r:
				r.append("open " + qn)
	pat = re.compile(TOOLING.get("keep_patterns", r"\bnot installed\b|\bready to install\b|\bwaiting\b"), re.I)
	days = float(TOOLING.get("keep_days", 14))
	now = time.time()
	for p in glob.glob(os.path.join(sdir, "*.md")):
		try:
			if now - os.path.getmtime(p) > days * 86400:
				continue
		except OSError:
			continue
		lines = [l.strip() for l in _status_lines(p) if l.strip()][-15:]
		hit = next((m.group(0) for m in (pat.search(l) for l in lines) if m), None)
		if hit:
			keep.setdefault(os.path.splitext(os.path.basename(p))[0], []).append('status says "%s"' % hit)
	return keep


def keep_match(name, keep=None):
	"""Reasons to keep a folder/job NAME (dated or not), [] = not kept. For cleanup tools: never delete when this is not empty."""
	keep = keep_jobs() if keep is None else keep
	k = _job_key(name)
	return [r for j, rs in sorted(keep.items()) if j == name or _job_key(j) == k for r in rs]


def keep_list(names_only=False):
	"""Print the jobs that no cleanup may delete (or only their names)."""
	keep = keep_jobs()
	if not keep:
		print("keep-list: nothing (no open question names a job, no status file says NOT installed/ready to install/waiting)")
		return
	cd = _agent_cache_dir()
	for j in sorted(keep):
		if names_only:
			print(j)
			continue
		cache = ""
		if cd:
			hits = [n for n in (os.listdir(cd) if os.path.isdir(cd) else []) if n == j or _job_key(n) == _job_key(j)]
			cache = " | cache: " + (", ".join(hits) if hits else "none")
		print("%-45s keep (%s)%s" % (j, "; ".join(keep[j]), cache))
	print("# cleanup tools must not delete these (they import keep_match() from master.py or read `master.py keep-list --names`)",
	      file=sys.stderr)


def close_status(job, reason, quiet=False):
	"""Append a dated close entry and STATUS: DONE. Return whether the file changed."""
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	p = job if os.path.isfile(job) else os.path.join(sdir, job + ".md")
	if not os.path.isfile(p):
		sys.exit("close-status: no status file %s" % rel_repo_path(p))
	if not _under(os.path.abspath(p), sdir) or not _under(os.path.realpath(p), os.path.realpath(sdir)):
		sys.exit("close-status: %s is not inside the status folder %s" % (rel_repo_path(p), rel_repo_path(sdir)))
	if _looks_finished(p):
		if not quiet:
			print("close-status: %s already ends with a STATUS line: unchanged" % rel_repo_path(p))
		return False
	with open(p, "rb") as f:
		raw = f.read()
	nl = "\r\n" if b"\r\n" in raw else "\n"
	lead = "" if not raw or raw.endswith(b"\n") else nl
	with open(p, "a", encoding="utf-8", newline="") as f:
		f.write(lead + "- %s closed by the master (close-status): %s%sSTATUS: DONE%s" % (time.strftime("%Y-%m-%d %H:%M"), reason, nl, nl))
	if not quiet:
		print("closed %s (STATUS: DONE)" % rel_repo_path(p))
	return True


def close_proven_statuses(dry):
	"""Close reports backed by a recorded result and closed tasks. The caller holds the registry lock."""
	procs = read_procs()
	reports = unregistered_status_files(procs=procs, include_old_registered=True)
	closed, warnings = set(), []
	proven = finished_without_status(procs, {t_num(t) for t in t_load()[2]}, reports)
	if not proven:
		return closed, warnings
	keep = keep_jobs()
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	sroot = os.path.realpath(sdir)
	entries = _status_entries(procs)
	held_parents = {_status_parent(os.path.join(sdir, job + ".md"), entries) for job in keep}
	live_paths, live_names, live_details = set(), set(), []
	for e in procs:
		for field in ("pid", "launcher_pid", "worker_pid"):
			pid = e.get(field)
			start = e.get(field.replace("pid", "lstart"))
			if pid and (proc_alive(dict(pid=pid, lstart=start)) if start else PC.pid_alive(pid) is not False):
				if e.get("status"):
					path = status_abspath(e["status"])
					live_paths.add(os.path.realpath(_status_parent(path, entries) or path))
				if e.get("kind") == "agent":
					live_names.update((e.get("agent"), e.get("agent_id")))
				else:
					live_names.add(e.get("owner"))
					live_details.append(" ".join(e.get(k) or "" for k in ("what", "log", "cmd")))
				break
	for p, e in proven.items():
		job = e["agent"]
		stem = os.path.splitext(os.path.basename(p))[0]
		resolved = os.path.realpath(p)
		if resolved in live_paths or {job, stem, e.get("agent_id") or job} & live_names:
			continue
		if live_details and any(re.search(r"(?<![\w-])(?:%s|%s)(?![\w-])" % (re.escape(job), re.escape(stem)), line)
		                        for line in live_details):
			continue
		if p in held_parents or keep_match(job, keep) or keep_match(stem, keep) or os.path.islink(p) or not _under(resolved, sroot):
			continue
		try:
			if dry or close_status(p, "recorded agent result and all linked tasks closed", quiet=True):
				closed.add(p)
		except (OSError, SystemExit) as ex:
			warnings.append("could not close %s: %s" % (rel_repo_path(p), ex))
	return closed, warnings


_OLD_FINAL = re.compile(r"(?i)\bstatus:?\s*\**\s*(done|failed|partial)\b")


def close_candidates(days=None):
	"""9.6.0. Status files changed in the last
	TOOLING["close_scan_days"] days (default 14) without a final STATUS line and without a RUNNING registry entry, where the work
	looks over: a DONE task in the tasks file names the job, or the file has been quiet for over 24 h. -> [(job, path, [why])]."""
	days = float(TOOLING.get("close_scan_days", 14)) if days is None else days
	sdir = os.path.join(REPO, TOOLING.get("status_dir", "docs/agent-status"))
	entries = _status_entries(read_procs())
	try:
		done = t_load()[2]
	except Exception:
		done = []
	now = time.time()
	out = []
	for p in glob.glob(os.path.join(sdir, "*.md")):
		if _status_parent(p, entries):
			continue
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > days * 86400 or _looks_finished(p):
			continue
		tail = [l.strip() for l in _status_lines(p) if l.strip()][-3:]
		if any(_OLD_FINAL.search(l) for l in tail):
			continue	# older files end with "Status: DONE" / "## Status: DONE ..." (before the STATUS: rule): finished
		es = entries.get(os.path.normpath(p), [])
		if any(not e.get("archived") and agent_state(e) == "RUNNING" for e in es):
			continue
		if es and all(e.get("archived") for e in es):
			continue
		job = os.path.splitext(os.path.basename(p))[0]
		why = []
		for e in done:
			if re.search(r"(?<![\w-])(" + re.escape(job) + "|" + re.escape(_job_key(job)) + r")(?![\w-])", e) and len(_job_key(job)) >= 6:
				why.append("T%d done" % t_num(e))
		if now - t > 86400 and not status_handoff(p):	# a handed-off job waits for its successor
			why.append("quiet %d h" % ((now - t) // 3600))
		if why:
			out.append((job, p, why))
	return sorted(out, key=lambda x: os.path.getmtime(x[1]), reverse=True)


def _nag_once(rows, hours=24):
	"""T80: rows [(job, ...)] not announced in the last HOURS; records the announcement in STATE/close-nag.json (best effort)."""
	path = os.path.join(STATE, "close-nag.json")
	now = time.time()
	fresh = []

	def update(seen):
		"""Pick the rows not announced within HOURS and record them."""
		fresh.extend(r for r in rows if now - seen.get(r[0], 0) > hours * 3600)
		if not fresh:
			return None
		for r in fresh:
			seen[r[0]] = now
		return {k: v for k, v in seen.items() if now - v < 7 * 86400}
	sf = PC.state_files()
	try:
		locked_json_update(path, update)
	except sf.LockTimeout:
		pass	# nothing was recorded: the next call announces it
	except Exception:
		if not fresh:
			update(sf.read_json(path, {}, dict))
	return fresh


def close_auto(dry=False):
	"""T80: close-status --auto: close every candidate whose task is done or whose last line starts a report label (DONE:/CHECKS:/.../COST:)."""
	n = 0
	for j, p, w in close_candidates():
		last = [l.strip() for l in _status_lines(p) if l.strip()][-1:] or [""]
		if not (any(x.endswith("done") for x in w) or re.match(r"^\W*(%s)\W*:" % "|".join(_REPORT_LABELS), last[0], re.I)):
			continue
		if dry:
			print("would close %s (%s)" % (j, ", ".join(w)))
		else:
			close_status(j, "auto-closed: work over (task done or report written)")
		n += 1
	print("%s %d status file(s)" % ("would close" if dry else "closed", n))
	return n


def close_lines(claim_view=False, show=None):
	"""claim: one summary line; status-all: one line per file (newest TOOLING["close_show"], default 10); close-status --list: all."""
	rows = close_candidates()
	if not rows:
		return 0
	if claim_view:
		rows = _nag_once(rows)	# T80: each file is announced once per 24 h
		if not rows:
			return 0
		print("NO STATUS LINE but over: %d status file(s) (T-task done or quiet > 24 h); look at the end of each, then e.g. %s"
		      % (len(rows), " | ".join('master.py close-status %s "why"' % j for j, p, w in rows[:3]))
		      + (" ... (all: master.py close-status --list; close them all: close-status --all \"why\")" if len(rows) > 3 else ""))
		return len(rows)
	show = int(TOOLING.get("close_show", 10)) if show is None else show
	for j, p, w in rows[:show]:
		print('%s NO STATUS LINE (%s) | %s -> master.py close-status %s "reason"' % (j, ", ".join(w), status_last(p)[:90], j))
	if len(rows) > show:
		print("... %d more status files without a STATUS line whose work looks over: master.py close-status --list" % (len(rows) - show))
	return len(rows)


def close_all(reason, min_hours=24.0, dry=False):
	"""9.7.0: close-status for every close_candidates() row not updated for MIN_HOURS or more. Returns how many."""
	now = time.time()
	n = 0
	for j, p, w in close_candidates():
		if now - os.path.getmtime(p) < min_hours * 3600:
			continue
		if dry:
			print("would close %s (%s)" % (j, ", ".join(w)))
		else:
			close_status(j, reason)
		n += 1
	print("%s %d status file(s)" % ("would close" if dry else "closed", n))
	return n


_CODE_EXTS = (".java", ".kt", ".scala", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".cs", ".c", ".cpp", ".h", ".hpp", ".swift", ".m", ".py")


def _agent_texts(e):
	"""Texts of an agent's status file and brief (used to match files and tasks)."""
	out = []
	paths = [status_abspath(e.get("status"))]
	bd = briefs_dir()
	if bd and e.get("agent"):
		paths.append(os.path.join(REPO, bd, e["agent"] + ".md"))
	for p in paths:
		try:
			with open(p, encoding="utf-8", errors="replace") as f:
				out.append(f.read()[-200000:])
		except Exception:
			pass
	return "\n".join(out)


def code_agents(paths=()):
	"""9.6.0. RUNNING agents whose status file or brief
	names one of PATHS (file name or class name) -> (agent, "touch", names); other RUNNING agents that name any source file with a
	TOOLING["code_exts"] extension -> (agent, "code", names)."""
	exts = tuple(TOOLING.get("code_exts") or _CODE_EXTS)
	ext_re = re.compile(r"[\w$-]+(?:%s)(?![\w])" % "|".join(re.escape(x) for x in exts))
	names = set()
	for p in paths:
		b = os.path.basename(p)
		names.add(b)
		if len(os.path.splitext(b)[0]) >= 6:
			names.add(os.path.splitext(b)[0])
	out = []
	for e in read_procs():
		if e.get("kind") != "agent" or e.get("archived") or agent_state(e) != "RUNNING":
			continue
		txt = _agent_texts(e)
		hit = sorted(n for n in names if re.search(r"(?<![\w$])" + re.escape(n) + r"(?![\w$])", txt))
		if hit:
			out.append((e.get("agent", "?"), "touch", hit[:5]))
		else:
			code = sorted(set(ext_re.findall(txt)))
			if code:
				out.append((e.get("agent", "?"), "code", code[:3]))
	return out


def build_hint():
	"""After agent-done / claim: no code agent RUNNING and the build check (TOOLING["build_check"], argv run in the project) says
	stale (exit 1) -> one line "compile now". Silent when not configured, fresh, a code agent still runs, or MASTER_NO_BUILD_CHECK=1."""
	cmd = TOOLING.get("build_check")
	if not cmd or os.environ.get("MASTER_NO_BUILD_CHECK") == "1":
		return
	run = code_agents()
	if run:
		print("build: not checked, code agent(s) still RUNNING: %s (compile the main build when the last one finishes)"
		      % ", ".join(a for a, k, n in run[:5]))
		return
	try:	# 9.7.0: an agent nobody registered is invisible to code_agents(); a fresh UNREGISTERED status file may be one editing code
		active = [os.path.splitext(os.path.basename(p))[0] for p, t, quiet, k in unregistered_status_files()
		          if k == "UNREGISTERED" and not quiet]
	except Exception:
		active = []
	if active:
		print("build: not checked, UNREGISTERED agent status file(s) updated in the last hour: %s (agent-add them, or wait until they "
		      "end with STATUS:, then compile)" % ", ".join(active[:5]))
		return
	try:
		r = subprocess.run(list(cmd), cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
	except Exception as ex:
		print("build: check failed to run (%s)" % ex)
		return
	if r.returncode == 1:
		first = (r.stdout.decode("utf-8", "replace").strip().splitlines() or ["stale"])[0][:160]
		print("BUILD STALE and no code agent RUNNING -> compile the main build now (%s) | %s" % (TOOLING.get("build_cmd") or "your build", first))


def context_cap_installed(prov=None):
	"""9.6.0: True when a hook settings file of the provider object PROV (default: the default provider) names context-cap-hook.py
	(the hook is opt-in)."""
	prov = prov or P.get_provider(P.DEFAULT_PROVIDER)
	for f in (prov.settings_files(REPO) if prov else []):
		try:
			with open(f, encoding="utf-8") as fh:
				if "context-cap-hook" in fh.read():
					return True
		except Exception:
			pass
	return False


def context_cap_off():
	"""9.8.0: True when the project config switches the cap off on purpose ("context_cap": false or {"enabled": false})."""
	c = CONFIG.get("context_cap")
	if c is False or (isinstance(c, dict) and c.get("enabled") is False):
		return True
	h = CONFIG.get("context_cap_hook")	# 9.9.0: "off" (also false / "false" / "no" / "disabled") = no cap on purpose
	return h is False or str(h).strip().lower() in ("off", "false", "no", "disabled")


def context_cap_line():
	"""Print a warning when the session's host lacks the context-cap hook (silent when disabled or for hosts without a
	context-cap example, Provider.CONTEXT_CAP_EXAMPLE)."""
	if context_cap_off():
		return
	prov = P.get_provider(session_provider() or P.DEFAULT_PROVIDER)
	if prov is None or not prov.CONTEXT_CAP_EXAMPLE:	# T80: no nag for hosts that have no context-cap hook
		return
	if not context_cap_installed(prov):
		print("CONTEXT CAP hook NOT installed (no context-cap-hook.py in %s): sub-agents are never told to finish at the cap; "
		      "merge %s of the kit into %s, or set \"context_cap_hook\": \"off\" in the configuration file for no cap" % (", ".join(os.path.relpath(f, REPO) if PC.path_under(f, REPO) else f
		                                                 for f in prov.settings_files(REPO)), prov.CONTEXT_CAP_EXAMPLE, prov.HOOKS_FILE))


def tier_question_lines():
	"""claim: one open question per enabled provider whose tier table lacks a usable model (P.tier_gaps), with a recommendation per tier.

	Enabled providers = general settings "enabled_providers" unless "follow_master_only" (default true) or none is saved: then the
	session's provider. The question's Where field `tier-models:PROVIDER:TIERS` is the key: no second question while one for the
	provider is open, none again for the same tier set once answered. Nothing is configured automatically."""
	settings = P.saved_settings(STATE, CONFIG)
	saved = [p for p in dict.fromkeys(settings.get("enabled_providers") or []) if p in P.PROVIDERS]
	enabled = [session_provider() or P.DEFAULT_PROVIDER] if settings.get("follow_master_only", True) or not saved else saved
	_, opn, ans = q_load()
	for pid in enabled:
		gaps = P.tier_gaps(pid, CONFIG, settings)
		if not gaps:
			continue
		key = "tier-models:%s:%s" % (pid, ",".join(gaps))
		prefix = "tier-models:%s:" % pid
		if any(q_field(e, "Where").startswith(prefix) for e in opn) or any(q_field(e, "Where") == key for e in ans):
			continue
		cur = P.model_tiers(CONFIG, settings).get(pid) or {}
		rec = "; ".join("%s=%s" % (t, m or "no listed model fits") for t, m in gaps.items())
		now = "; ".join("%s=%s" % (t, cur.get(t) or "unset") for t in gaps)
		text = ("Provider %s has no usable model for tier(s) %s. Which models should it use? (a) use the recommendation: %s; "
		        "(b) keep the current names: %s. To apply (a) set model_tiers.%s in session-master-config.json or in the dashboard "
		        "Providers settings; nothing is set automatically." % (pid, ", ".join(gaps), rec, now, pid))
		q_add(text, board=pid, where=key, title="Model tiers for %s: %s" % (pid, ", ".join(gaps)),
		      default="a" if all(gaps.values()) else "b")


def lessons_claim_lines():
	"""claim: 9.6.0 lines (each best effort)."""
	for fn in (lambda: close_lines(claim_view=True), context_cap_line, build_hint, ledger_hint, tier_question_lines):
		try:
			fn()
		except (Exception, SystemExit):
			pass


_Q_OPT = re.compile(r"\(([a-e])\)\s*(.+?)(?=\s*[;,.]?\s*\([a-e]\)\s|$)", re.S)


def q_options(text):
	"""{letter: option text} from "(a) ... (b) ..." in a question (first line of each option, max 70 chars)."""
	out = {}
	for m in _Q_OPT.finditer(text or ""):
		if m.group(1) not in out:
			out[m.group(1)] = m.group(2).strip().rstrip(";,.")[:70]
	return out if len(out) >= 2 else {}


def q_default(e):
	"""The default answer text (`- Default (OK =):` line) of a question entry."""
	m = re.search(r"(?m)^- Default \(OK =\): (.*)$", e)
	return m.group(1).strip() if m else ""


def q_ok(e):
	"""9.6.0: what a bare OK means for this question."""
	d = q_default(e)
	if d:
		return "OK = " + d
	if q_options(q_field(e, "Question")):
		return "OK = ? (options, no default: ask for the letter)"
	return ""


def q_note(nums):
	"""Short text for a demo turn log: per question its options and what OK means."""
	head, opn, ans = q_load()
	parts, evs = [], []
	for n in nums:
		e = next((x for x in opn if q_num(x) == n), None)
		if not e:
			continue
		o = q_options(q_field(e, "Question"))
		d = q_default(e)
		letters = "/".join("(%s)" % k for k in sorted(o))
		part = ""
		if d:
			part = "Q%d %sOK = %s" % (n, letters + "; " if letters else "", d)
		elif letters:
			part = "Q%d %s: say the letter" % (n, letters)
		if part:
			parts.append(part)
			evs.append({"kind": "q", "id": n, "event": "note", "text": part})
	print(" | ".join(parts))
	if evs and ledger_mode():
		try:
			ledger_append(evs)
		except SystemExit:
			pass	# a non-master session may print the note; only the master records it


def missing_args_text(usage, title, text_args, what):
	"""Return `usage` plus a line that names what t-add/q-add lack: the --title option, the free text, or an option where the text belongs."""
	gaps = []
	if not title:
		gaps.append('--title "short title"')
	if not text_args:
		gaps.append(what)
	elif text_args[0].startswith("-"):
		gaps.append("%s (the first argument %r looks like an option; put the text last or after --)" % (what, text_args[0]))
	return usage + "\n  missing: " + ", ".join(gaps or ["a valid argument"]) + "; nothing was added"


def _opt(args, name, default=None, usage=None):
	"""Remove `name VALUE` from args and return VALUE (or default); a flag without value exits (code 2 with the usage text when given)."""
	if name in args:
		i = args.index(name)
		if i + 1 >= len(args):
			if usage:
				sys.stderr.write(usage + "\n  missing: a value after " + name + "; nothing was changed\n")
				sys.exit(2)
			sys.exit("missing value for " + name)
		v = args[i + 1]
		del args[i:i + 2]
		return v
	return default


def _picture_args(args, usage):
	"""Remove repeatable picture flags, rejecting a missing path."""
	pictures = []
	while "--picture" in args:
		i = args.index("--picture") + 1
		if i == len(args) or not args[i] or args[i].startswith("--"):
			sys.exit(usage + "\nmissing path after --picture")
		pictures.append(_opt(args, "--picture"))
	return pictures


CAFFEINE = os.path.join(STATE_DIR, "caffeine.json")
# commands that mean "work is going on": each one keeps the Mac awake for the next hour (the master session manages caffeine)
CAFFEINE_ACTIONS = ("claim", "agent-add", "proc-add", "after-demo", "brief", "proc-wait", "post")


def caffeine(minutes=60, quiet=False):
	"""(Re)start ONE detached keep-awake process owned by the master for MINUTES from now (0 = stop). each OS uses its own keep-awake tool (see platform_compat.py); no tool = no-op.
	Never shortens a longer keep-awake the master already holds."""
	argv = keepawake_argv(max(1, int(minutes * 60)))
	if not argv:
		return
	os.makedirs(STATE_DIR, exist_ok=True)
	with open(CAFFEINE + ".lock", "a+") as g:	# one keep-awake process even when sessions call this at the same time
		lock_ex(g)
		_caffeine_locked(argv, minutes, quiet)


def _caffeine_locked(argv, minutes, quiet):
	"""Body of caffeine(), run under the caffeine lock: reuse a running keep-awake that covers MINUTES, else restart it."""
	st = _read_json(CAFFEINE, {})
	pid, until = st.get("pid"), st.get("until", 0)
	running = keepawake_alive(pid, st.get("lstart"))
	want = time.time() + minutes * 60
	if minutes and running and until >= want - 120:	# already covers the next MINUTES (2 min slack: no restart on every call)
		return
	if running:
		try:
			terminate(pid)
		except Exception:
			pass
	if not minutes:
		_write_json(CAFFEINE, {})
		if not quiet:
			print("caffeine: stopped")
		return
	if "-c" in argv:	# a Python child: the process list shows the project it belongs to
		argv = argv + [PROJECT]
	p = subprocess.Popen(argv, **detach_kwargs(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	_write_json(CAFFEINE, {"pid": p.pid, "lstart": proc_start_time(p.pid), "until": want})
	if not quiet:
		print(f"caffeine: machine kept awake until {time.strftime('%H:%M', time.localtime(want))} (pid {p.pid})")


def caffeine_status():
	"""Print whether the keep-awake process is on and until when."""
	st = _read_json(CAFFEINE, {})
	if st.get("until", 0) > time.time():
		print(f"caffeine: on until {time.strftime('%H:%M', time.localtime(st['until']))} (pid {st.get('pid')})")
	else:
		print("caffeine: off")




CONTEXT_TUNE_USAGE = ("usage: master.py context-tune [--json] [--dry-run] [--ledger FILE] [--apply MODEL] [--apply-claude [--settings FILE]]\n"
                      "       master.py context-tune --history [N] [--model MODEL] [--json]\n")


COMPACT_READY_USAGE = "usage: master.py compact-ready [--json] [--transcript FILE]\n"
GIT_OPERATION_MARKERS = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("CHERRY_PICK_HEAD", "cherry-pick"),
                         ("REVERT_HEAD", "revert"), ("index.lock", "git write (index.lock)"))


def _git_operation():
	"""Return the name of the git merge/rebase/cherry-pick/revert or index write in progress in the project, else None."""
	gd = os.path.join(REPO, ".git")
	if os.path.isfile(gd):	# worktree / submodule: ".git" is a file "gitdir: PATH"
		try:
			with open(gd, encoding="utf-8") as f:
				line = f.read().strip()
			if line.startswith("gitdir:"):
				gd = os.path.normpath(os.path.join(REPO, line[7:].strip()))
		except OSError:
			return None
	for name, label in GIT_OPERATION_MARKERS:
		if os.path.exists(os.path.join(gd, name)):
			return label
	return None


def compact_ready_facts(transcript=None, now=None):
	"""Return the readiness facts of the master (see context_tuning.compact_readiness): running agents and processes, unread inbox
	posts, handover staleness, git operation in progress and, with a TRANSCRIPT, the seconds since its last model request."""
	facts = {"agents": [], "procs": [], "inbox": 0, "handover": None, "git_op": _git_operation(), "idle_seconds": None}
	for e in read_procs():
		if e.get("archived"):
			continue
		if e.get("kind") == "agent":
			if agent_state(e) == "RUNNING":
				facts["agents"].append(e.get("agent"))
		elif not e.get("done") and proc_alive(e):
			facts["procs"].append(str(e.get("what") or e.get("pid")))
	posts, cur = read_inbox()
	facts["inbox"] = max(0, len(posts) - cur)
	try:
		a = handover_age()
	except Exception:
		a = None
	if a:
		mins, tracked, _untracked = a
		facts["handover"] = {"minutes": mins, "tracked": tracked, "stale": bool(tracked > STALE_FILES or mins > STALE_HOURS * 60)}
	if transcript and os.path.isfile(transcript):
		ts = P.last_request_timestamp(transcript, main_only=True)
		if ts:
			facts["idle_seconds"] = max(0.0, (time.time() if now is None else now) - ts)
	return facts


def compact_ready_cmd(args):
	"""`compact-ready [--json] [--transcript FILE]`: print READY or DEFERRED with the reasons the master is not idle yet.

	Checks running sub-agents and registered processes, unread inbox posts, a stale handover, a git merge/rebase in progress and,
	with --transcript (the hook passes the session's), the time since the last model request. `main_context.auto_compact.require_idle`
	false makes it always READY. Read-only. Returns the exit code: 0 READY, 1 DEFERRED, 2 bad arguments.
	"""
	T = _submod("context_tuning")
	tp = _opt(args, "--transcript")
	bad = [a for a in args if a.startswith("-") and a != "--json"]
	if bad:
		sys.stderr.write(COMPACT_READY_USAGE + "  unknown option: %s\n" % bad[0])
		return 2
	main_cfg = CONFIG.get("main_context") if isinstance(CONFIG.get("main_context"), dict) else {}
	cfg = T.compact_config(main_cfg)
	facts = compact_ready_facts(tp) if cfg["require_idle"] else {}
	res = T.compact_readiness(facts, cfg)
	res["facts"] = facts
	if "--json" in args:
		print(json.dumps(res, indent=1, sort_keys=True))
	elif res["ready"]:
		print("compact-ready: READY" + ("" if cfg["require_idle"] else " (require_idle is off)"))
	else:
		print("compact-ready: DEFERRED: " + "; ".join(res["reasons"]))
	return 0 if res["ready"] else 1


def _ktok(v):
	"""Return the token count V as "123k", or "-" when V is not a number."""
	return "%dk" % (v // 1000) if type(v) in (int, float) else "-"


def _context_tune_start_load():
	"""Return the start-load estimate in tokens (files loaded at session start, as `master.py start-load` counts them), or None."""
	try:
		import io
		saved = sys.stdout
		sys.stdout = io.StringIO()
		try:
			total = start_load()
		finally:
			sys.stdout = saved
		return int(total) // int((CONFIG.get("start_load") or {}).get("token_chars", 4))
	except Exception:
		return None


def _context_tune_history(T, args):
	"""Print the newest N lines of the tuning history and the recommendation trend per model; return the exit code."""
	i = args.index("--history")
	n = int(args[i + 1]) if i + 1 < len(args) and args[i + 1].isdigit() else 20
	rows = T.read_history(STATE, n, _opt(args, "--model"))
	if "--json" in args:
		for r in rows:
			print(json.dumps(r, sort_keys=True))
		return 0
	if not rows:
		print("context-tune history: no recompute recorded yet (%s)" % T.history_path(STATE))
		return 0
	print("context-tune history: newest %d line(s) of %s" % (len(rows), T.history_path(STATE)))
	trend = {}
	for r in rows:
		model = r.get("model") or "?"
		if r.get("skipped"):
			kept = ", limit %s kept" % _ktok(r["hard"]) if r.get("hard") else ""
			print("  %s  %-24s skipped: %s%s" % (r.get("ts", "?"), model, r["skipped"], kept))
		else:
			state = "applied" if r.get("applied") else ("differs" if r.get("differs") else ("active" if r.get("hard") else "none"))
			print("  %s  %-24s %s -> %s %-7s (recommended %s, optimum %s)  sessions %s (measured %s)  start %s warm %s "
			      "+%.1fk/request  restart $%.2f" % (r.get("ts", "?"), model, _ktok(r.get("previous")), _ktok(r.get("hard")), state,
			      _ktok(r.get("recommended")), _ktok(r.get("optimum")), r.get("sessions", "-"), r.get("measured", "-"),
			      _ktok(r.get("base")), _ktok(r.get("warm")), float(r.get("growth") or 0) / 1000.0, float(r.get("restart_usd") or 0)))
		if type(r.get("recommended")) is int and (not trend.get(model) or trend[model][-1] != r["recommended"]):
			trend.setdefault(model, []).append(r["recommended"])
	for model, values in sorted(trend.items()):
		print("  trend %-24s %s (recommended)" % (model, " -> ".join(_ktok(v) for v in values)))
	return 0


def _context_tune_apply(T, doc, model, dry):
	"""Make the recommendation of MODEL in the tuning document DOC its active limit (not with DRY); print the result and return the exit code."""
	e = (doc.get("models") or {}).get(model)
	if not isinstance(e, dict) or type(e.get("recommended")) is not int:
		sys.stderr.write("context-tune: no recommendation for %s%s\n" % (model, ": " + e["skipped"] if isinstance(e, dict) and e.get("skipped") else
		                 " (models: %s)" % (", ".join(sorted(doc.get("models") or {})) or "none")))
		return 2
	hard, soft = e["recommended"], e.get("recommended_soft") or e["recommended"]
	if dry:
		print("apply: %s -> %s hard / %s soft (dry run, nothing written)" % (model, _ktok(hard), _ktok(soft)))
		return 0
	try:
		T.apply_limits(STATE, CONFIG, model, hard, soft, P.write_atomic, provider=e.get("provider") or "")
	except ValueError as ex:
		sys.stderr.write("context-tune: %s not changed: %s\n" % (model, ex))
		return 2
	print("apply: %s -> %s hard / %s soft (active, applied)" % (model, _ktok(hard), _ktok(soft)))
	win = T.native_window_update(PROJECT, CONFIG, e.get("provider"), model, hard, P)
	if win:
		print("apply: native window %s %s -> %s in %s (open sessions need a restart)" % (model, win["old"], win["new"], win["path"]))
	return 0


def context_tune_cmd(args):
	"""`context-tune [--json] [--dry-run] [--ledger FILE] [--apply-claude [--settings FILE]] | --history [N]`: per-model master limits.

	Reads <state>/session-stats.jsonl (or FILE), prints per model the inputs (sessions, start and warm-up context, growth, restart
	cost) and the result (optimum, recommended and active limit, cost per useful request), or the JSON document, and saves it to
	<state>/context-limits.json plus one history line per model unless --dry-run. --history [N] prints the newest N history lines
	and the recommendation trend instead. The tuning only recommends: `--apply MODEL` makes the recommended hard and soft limit of MODEL its active
	limit (also when the tuning is off; a native Claude window that is already set in the settings file moves with it). --apply-claude also writes `modelSettings.<model>.autoCompactWindow` for the Claude models into the Claude
	settings file (default: main_context.auto_compact.claude_settings, else .claude/settings.local.json).
	Returns the exit code (2 = bad arguments or unwritable settings file).
	"""
	T = _submod("context_tuning")
	known = ("--json", "--dry-run", "--apply", "--apply-claude", "--ledger", "--settings", "--history", "--model")
	bad = [a for i, a in enumerate(args) if a.startswith("-") and a not in known]
	if bad:
		sys.stderr.write(CONTEXT_TUNE_USAGE + "  unknown option: %s\n" % bad[0])
		return 2
	if "--history" in args:
		return _context_tune_history(T, args)
	dry = "--dry-run" in args
	main_cfg = CONFIG.get("main_context") if isinstance(CONFIG.get("main_context"), dict) else {}
	ledger = _opt(args, "--ledger")
	apply_model = _opt(args, "--apply", usage=CONTEXT_TUNE_USAGE)
	doc = T.run_tune(STATE, CONFIG, P, ledger=ledger, save=not dry)
	if "--json" in args:
		print(json.dumps(doc, indent=1, sort_keys=True))
	else:
		models = doc.get("models") or {}
		tune = T.tune_config(CONFIG)
		tuned = sum(1 for e in models.values() if type(e.get("recommended")) is int)
		compact = doc.get("mode") == "compact"
		print("context-tune: %d model(s), %d with a recommendation, from %d ledger row(s); restart = %s%s" % (
		      len(models), tuned, doc.get("ledger_rows", 0),
		      "compaction" if compact else "new session (warm-up %d requests + handover)" % tune["warmup_requests"],
		      "" if dry else " -> " + T.tuned_path(STATE)))
		if not tune["enabled"]:
			print("  tuning is off: the hooks keep the configured limits (opt in: \"context_tuning\": {\"enabled\": true})")
		sl = _context_tune_start_load()
		if sl:
			print("  start-load estimate: ~%s tokens in the files loaded at session start (master.py start-load); the measured start "
			      "context below adds the system prompt and tools" % _ktok(sl))
		for model, e in sorted(models.items()):
			head = "  %s (%s, tier %s): %d session(s) in the window, %d in the ledger" % (
				model, e.get("provider"), e.get("tier"), e.get("sessions", 0), e.get("sessions_total", 0))
			if e.get("skipped"):
				print(head + "; skipped: %s%s" % (e["skipped"], "; previous limit %s kept" % _ktok(e["hard"]) if e.get("kept") else ""))
				continue
			print(head + " (%d with measured warm-up)" % e.get("measured", 0))
			print("    inputs: start %s, useful work from %s, growth +%.1fk/request, output %d/request, restart $%.2f (%s) + %d "
			      "request(s) at the limit" % (_ktok(e["base"]), _ktok(e["warm"]), e["growth"] / 1000.0, e.get("output_per_request", 0),
			      e["restart_usd"], "summary + cache write" if compact else "warm-up + handover output", e.get("handover_requests", 0)))
			if e.get("hard"):
				active = "active %s hard / %s soft%s" % (_ktok(e["hard"]), _ktok(e["soft"]), " (applied)" if e.get("applied") else "")
				active += "; the recommendation differs by more than %g %%" % (100.0 * float(tune["change_threshold"])) if e.get("differs") else ""
			else:
				active = "no active limit (the configured limits apply)"
			print("    recommended: %s hard / %s soft (optimum %s, floor %s, ceiling %s, window %s); %s" % (
			      _ktok(e["recommended"]), _ktok(e.get("recommended_soft")), _ktok(e["optimum"]), _ktok(e["floor"]), _ktok(e["ceiling"]),
			      _ktok(e.get("window")), active))
			print("    cost per useful request: $%.3f at the ceiling -> $%.3f at the recommended limit (-%.1f%%)%s" % (
			      e["usd_per_request_at_ceiling"], e["usd_per_request_recommended"], e["saving_pct"],
			      "; $%.3f at the active limit" % e["usd_per_request"] if e.get("usd_per_request") is not None else ""))
			if not (e.get("hard") == e["recommended"] and e.get("soft") == e.get("recommended_soft")):
				print("    apply: master.py context-tune --apply %s" % model)
		provs = sorted({e.get("provider") for e in models.values() if e.get("provider")})
		for p in provs:
			if T.compact_setting(p):
				print("  native auto-compaction (%s): %s" % (p, T.compact_setting(p)))
	if apply_model is not None:
		rc = _context_tune_apply(T, doc, apply_model, dry)
		if rc:
			return rc
	if "--apply-claude" in args:
		target = _opt(args, "--settings") or T.compact_config(main_cfg)["claude_settings"] or P.provider("claude").COMPACT_SETTINGS_FILE
		path = target if os.path.isabs(target) else os.path.join(PROJECT, target)
		windows = T.claude_windows(doc, CONFIG, P.saved_settings(STATE, CONFIG), P, STATE)
		try:
			changes = T.apply_claude_windows(path, windows, P.write_atomic, dry_run=dry)
		except (OSError, ValueError) as ex:
			sys.stderr.write("context-tune: %s not changed: %s\n" % (path, ex))
			return 2
		if not windows:
			print("apply-claude: no Claude model in the statistics yet; nothing written")
		for model, old, new in changes:
			print("apply-claude: %s autoCompactWindow %s -> %d%s" % (model, old if old is not None else "unset", new, " (dry run)" if dry else ""))
		if windows and not changes:
			print("apply-claude: %s already up to date" % path)
	return 0


def tooling_main(cmd, args):
	"""Dispatch for the v5 commands; True when handled."""
	args = list(args)
	if cmd in CAFFEINE_ACTIONS and os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			caffeine(60, quiet=True)
		except Exception:
			pass
	if cmd == "version":
		print(kit_version())
	elif cmd == "stats":	# stats [show|record|summary|brief|agent-tokens ...]; no args = record newest session + 3-line summary
		run_stats(args or ["brief"])
	elif cmd == "platform-check":	# self-test of the OS helpers; exit 0 = all OK
		sys.exit(platform_check())
	elif cmd == "caffeine":	# caffeine [MINUTES|stop|status]
		a = args[0] if args else "60"
		if a == "status":
			caffeine_status()
		else:
			caffeine(0 if a == "stop" else float(a))
	elif cmd == "after-demo":
		pid = _opt(args, "--pid")
		owner = _opt(args, "--from", "master")
		if not args or args[0].startswith("-"):	# 9.3.0 (kit gap 3): `after-demo --list` must not queue "--list" as a command
			sys.exit('usage: master.py after-demo [--pid N] [--from NAME] "command"  (nothing queued; to see the queue: master.py after-demo-list)')
		after_demo_add(" ".join(args), int(pid) if pid else None, owner)
	elif cmd == "after-demo-watch":
		after_demo_watch()
	elif cmd == "after-demo-list":
		after_demo_list()
	elif cmd == "demo-open":	# exit 0 = a demo GAME process is open (not just a demo script); prints it
		m = busy_matches(games_only="--any" not in args)
		print(f"open: {m[0][1]}" if m else "none open")
		sys.exit(0 if m else 1)
	elif cmd == "after-demo-clear":
		after_demo_clear()
	elif cmd == "q-add":
		usage = ('usage: master.py q-add --title "short title" [--board B] [--where "x,y"] [--asked YYYY-MM-DD] [--default a|TEXT] [--supersedes N]\n'
		         '        [--task N[,N]] [--agent JOB] [--session NAME] [--model ID] [--source chat|demo|review|agent-report] [--category C] [--blocks N[,N]] [--batch ID] [--project NAME] [--topic LABEL] [--approval] [--picture PATH ...] "question"\n'
		         '(--title is required; nothing was added)')
		pictures = _picture_args(args, usage)
		kw = {k: _opt(args, "--" + k, usage=usage) for k in ("board", "where", "title", "asked", "default", "supersedes", "topic")}
		if "--approval" in args:
			args.remove("--approval")
			kw["approval"] = True
		pv = {k: _opt(args, "--" + k, usage=usage) for k in ("task", "agent", "session", "model", "source", "category", "blocks", "batch")}	# 10.2.0
		project = _opt(args, "--project", usage=usage)	# 10.9.0: validated by q_add
		if not args or not kw.get("title") or args[0].startswith("-"):
			sys.exit(missing_args_text(usage, kw.get("title"), args, "question text"))
		if kw.get("supersedes"):
			try:
				kw["supersedes"] = int(str(kw["supersedes"]).lstrip("Qq"))
			except ValueError:
				sys.exit(usage)
		check_choice(pv["source"], _submod("ledger").Q_SOURCES, "--source")
		check_choice(pv["category"], _submod("ledger").Q_CATEGORIES, "--category")
		qtasks = parse_tasks(pv["task"]) if pv["task"] else []	# 10.10.0: one or several tasks the question comes from
		prov = {"task": (qtasks[0] if len(qtasks) == 1 else qtasks) if qtasks else None, "agent": pv["agent"], "session_name": pv["session"],
		        "model": pv["model"], "source": pv["source"], "category": pv["category"],
		        "blocks": parse_tasks(pv["blocks"]) if pv["blocks"] else None}
		kw["pictures"] = pictures
		q_add(" ".join(args), prov=prov, batch=pv["batch"], project=project, **{k: v for k, v in kw.items() if v})
	elif cmd == "q-picture":
		_submod("ledger").q_add_pictures(item_number(args[0]), args[1:])
	elif cmd == "q-edit":
		import argparse
		parser = argparse.ArgumentParser(prog="master.py q-edit", add_help=False, allow_abbrev=False)
		parser.add_argument("number", metavar="N")
		for flag, label in (("title", "T"), ("default", "D"), ("project", "NAME"), ("text", "QUESTION")):
			parser.add_argument("--" + flag, metavar=label)
		parser.add_argument("--picture", metavar="PATH", action="append", default=[], dest="pictures")
		parser.add_argument("--add-picture", metavar="PATH", action="append", default=[], dest="add_pictures")
		fields = vars(parser.parse_args(args))
		number = fields.pop("number")
		if not re.fullmatch(r"[Qq]?[0-9]+", number) or all(value in (None, []) for value in fields.values()):
			parser.error("provide a question number and at least one field to edit")
		_submod("ledger").q_edit(item_number(number), **fields)
	elif cmd in ("q-ask", "q-reply"):
		n = item_number(args.pop(0)) if cmd == "q-reply" else None
		literal = []
		if "--" in args:
			cut = args.index("--")
			args, literal = args[:cut], args[cut + 1:]
		pictures = _picture_args(args, 'usage: master.py q-reply N [--picture PATH ...] "RESPONSE"') if cmd == "q-reply" else []
		for flag in ("--project", "--topic" if cmd == "q-ask" else "--default"):
			if _opt_value_missing(args, flag, lambda value: not value.startswith("--")):
				sys.exit("missing value for " + flag)
		project = _opt(args, "--project")
		topic = _opt(args, "--topic") if cmd == "q-ask" else None
		default = _opt(args, "--default") if cmd == "q-reply" else None
		ask = cmd == "q-reply" and "--ask" in args
		if ask:
			args.remove("--ask")
		if default is not None and not ask:
			sys.exit("--default requires q-reply --ask.")
		if any(a.startswith("--") for a in args):
			sys.exit(f"Unknown option for {cmd}. Use -- before literal text.")
		_submod("ledger").chat_write("reply" if n else "ask", n, " ".join(args + literal), project, topic=topic, ask=ask, default=default, pictures=pictures)
	elif cmd == "q-read":
		if not args or not re.fullmatch(r"[Qq]?[1-9][0-9]*", args[0]) or args[1:] not in ([], ["--undo"]):
			sys.exit("usage: master.py q-read N [--undo]")
		n, read = item_number(args[0]), len(args) == 1
		_submod("ledger").set_question_read(n, read)
		print(f"Q{n} marked as {'read' if read else 'unread'}")
	elif cmd == "q-topic":
		if len(args) != 2 or item_number(args[0]) is None:
			sys.exit('usage: master.py q-topic N "LABEL"')
		_submod("ledger").chat_write("set", item_number(args[0]), topic=args[1])
	elif cmd == "q-export":
		usage = "usage: master.py q-export N [--auto on|off]"
		auto = _opt(args, "--auto", usage=usage)
		if len(args) != 1 or item_number(args[0]) is None or auto not in (None, "on", "off"):
			sys.exit(usage)
		try:
			topics, n = _submod("question_topics"), item_number(args[0])
			result = topics.export(n) if auto is None else topics.set_auto(n, auto == "on")
			print(result["message"])
		except OSError as ex:
			sys.exit(f"Could not export decisions: {ex}")
	elif cmd == "q-review":
		usage = "usage: master.py q-review N approve A|B|C [--note TEXT] | q-review N redo --note TEXT"
		note = _opt(args, "--note", "", usage=usage)
		if len(args) not in (2, 3) or item_number(args[0]) is None:
			sys.exit(usage)
		option = args[2].upper() if len(args) == 3 else None
		_submod("ledger").q_review(item_number(args[0]), args[1], option, note)
	elif cmd == "q-list":
		project = _opt(args, "--project")	# 10.9.0
		if ((project and "--unassigned" in args) or ("--master" in args and "--all" in args)
		        or set(args) - {"--unassigned", "--master", "--full", "--all"}):
			sys.exit("usage: master.py q-list [--all|--master] [--full] [--project NAME | --unassigned]")
		q_list("--all" in args, "--full" in args, _submod("ledger")._project_arg(project) if project else None, unassigned="--unassigned" in args, master="--master" in args)
	elif cmd == "q-asked" and args:
		reason = _opt(args, "--reason")	# 10.2.0
		if len(args) != 1:
			sys.exit('usage: master.py q-asked N [--reason "why asked again"]')
		q_asked(item_number(args[0]), reason)
	elif cmd == "q-answer" and len(args) >= 2:
		literal = []
		if "--" in args:	# everything after a bare `--` is the answer text, even when it starts with a dash or names an option
			cut = args.index("--")
			args, literal = args[:cut], args[cut + 1:]
		date = _opt(args, "--date")
		atype = check_choice(_opt(args, "--type"), _submod("ledger").ANSWER_TYPES, "--type")	# 10.2.0
		text = " ".join(args[1:] + literal)
		if not text.strip() or not args:
			sys.exit("usage: master.py q-answer N [--date D] [--type T] [--] ANSWER TEXT")
		q_answer(item_number(args[0]), text, date, atype)
	elif cmd == "q-handled":
		if not args or not re.fullmatch(r"[Qq]?[1-9]\d*(?:,[Qq]?[1-9]\d*)*", args[0]):
			sys.exit("usage: master.py q-handled N[,N] [NOTE]")
		_submod("ledger").q_handled(dict.fromkeys(item_number(n) for n in args[0].split(",")), " ".join(args[1:]))
	elif cmd == "q-done":
		reason = args[2:] if args[1:2] == ["--"] else args[1:]
		reason = " ".join(reason).strip()
		if reason and not reason.lower().startswith("closed by the master"):
			reason = "Closed by the master: " + reason	# the reason stays visible in q-show, q-history and the closed list
		q_answer(item_number(args[0]), reason or "closed", track=False)
	elif cmd in ("q-history", "t-history", "q-reopen", "t-reopen") and args and args[0].lstrip("QqTt").isdigit():
		k, act = cmd[0], cmd.split("-")[1]
		n = int(args.pop(0).lstrip("QqTt"))
		if act == "history":
			if args:
				sys.exit(f"usage: master.py {cmd} N")
			item_history(k, n)
		else:
			reason, note = _opt(args, "--reason"), _opt(args, "--note")	# 10.2.0
			pictures = _picture_args(args, 'usage: master.py q-reopen N [--picture PATH ...] ["DETAILS"]') if k == "q" else []
			if k == "q" and pictures and not args:
				item_reopen(k, n, reason, note, pictures=pictures)
				return True
			if k == "q" and args:
				default = _opt(args, "--default")
				if not args or any(a.startswith("--") for a in args):
					sys.exit('usage: master.py q-reopen N [--default TEXT] [--picture PATH ...] "DETAILS"')
				item_reopen(k, n, reason, note, text=" ".join(args), default=default, pictures=pictures)
				return True
			if args:
				sys.exit(f"usage: master.py {cmd} N [--reason {'|'.join(_submod('ledger').REWORK_REASONS)}] [--note TEXT]")
			item_reopen(k, n, check_choice(reason, _submod("ledger").REWORK_REASONS, "--reason") if k == "t" else reason, note)
	elif cmd == "t-trace":	# whole stored history of one task (task_trace.py)
		_submod("task_trace").command(args)
	elif cmd in ("t-show", "q-show") and len(args) == 1 and args[0].lstrip("QqTt").isdigit():	# T80
		_submod("ledger").item_show(cmd[0], int(args[0].lstrip("QqTt")))
	elif cmd in ("t-set", "t-redo", "t-spend", "t-wait", "t-link", "t-size", "t-check", "q-cost", "q-rule"):	# 10.2.0
		ledger_field_cmd(cmd, args)
	elif cmd == "report":	# 10.2.0
		report_cmd(args)
	elif cmd == "ledger-stats":
		ledger_stats()
	elif cmd == "ledger-import":
		ledger_import()
	elif cmd == "t-add":
		usage = 'usage: master.py t-add --title "short title" [--source S] [--added YYYY-MM-DD] [--category C] [--batch ID] [--project NAME] [--only-provider PROVIDER] [--after DEPENDENCIES] [--est DURATION] "task"'
		literal = None
		if "--" in args:	# everything after a bare "--" is task text, even if it starts with "-"
			k = args.index("--")
			literal, args = args[k + 1:], args[:k]
		title, source, added = _opt(args, "--title", usage=usage), _opt(args, "--source", "user", usage), _opt(args, "--added", usage=usage)
		category, batch = _opt(args, "--category", usage=usage), _opt(args, "--batch", usage=usage)	# 10.2.0
		project = _opt(args, "--project", usage=usage)	# 10.9.0
		project = _submod("ledger")._project_arg(project) if project else None
		only_provider = _opt(args, "--only-provider", usage=usage)
		after = _opt(args, "--after", usage=usage)
		est = _opt(args, "--est", usage=usage)
		if est and not re.fullmatch(r"[0-9][0-9a-zA-Z.]*", est):
			sys.exit("usage: --est needs a duration such as 30m or 2h")
		if only_provider and _submod("ledger")._only_provider_arg(only_provider) == "none":
			sys.exit("usage: --only-provider needs a provider id (none only clears it with t-set)")
		only_provider = _submod("ledger")._only_provider_arg(only_provider) if only_provider else None
		if literal is not None:
			args = args + literal
			if not args or not title:
				sys.exit(missing_args_text(usage, title, args, "task text"))
		elif not args or not title or args[0].startswith("-"):
			sys.exit(missing_args_text(usage, title, args, "task text"))
		t_add(" ".join(args), title, source, added, check_choice(category, _submod("ledger").T_CATEGORIES, "--category"), batch, project, only_provider, after=after, est=est)
	elif cmd == "t-list":
		project = _opt(args, "--project")	# 10.9.0
		only_provider = _opt(args, "--only-provider")
		if project and "--unassigned" in args:
			sys.exit("usage: master.py t-list [--all] [--full | --flat] [--paused] [--project NAME | --unassigned] [--only-provider PROVIDER]")
		t_list("--all" in args, "--full" in args, _submod("ledger")._project_arg(project) if project else None,
		       paused_only="--paused" in args, unassigned="--unassigned" in args,
		       only_provider=_submod("ledger")._only_provider_arg(only_provider) if only_provider else None, flat="--flat" in args)
	elif cmd == "t-provider-check":	# exit 1 with the reason when PROVIDER may not run one of the tasks N[,N] (bound to another provider, or BLOCKED)
		provider = _opt(args, "--provider")
		if not provider or len(args) != 1 or not re.fullmatch(r"[Tt]?\d+(,[Tt]?\d+)*", args[0]):
			sys.exit("usage: master.py t-provider-check --provider PROVIDER N[,N]")
		for n in [int(x.lstrip("Tt")) for x in args[0].split(",")]:
			ok, why = _submod("ledger").task_provider_check(n, provider.strip().lower())
			if not ok:
				sys.exit(why)
		print("ok")
	elif cmd in ("t-project", "q-project"):	# 10.10.0
		_submod("ledger").project_cmd(cmd, args)
	elif cmd == "push-record":	# 10.10.0
		if len(args) != 1:
			sys.exit("usage: master.py push-record HASH")
		_submod("ledger").push_record(args[0])
	elif cmd == "push-check":	# 10.10.0
		lim = _opt(args, "--limit")
		if args:
			sys.exit("usage: master.py push-check [--limit N]   (exit 1 when the next push would exceed the daily limit)")
		sys.exit(_submod("ledger").push_check(lim))
	elif cmd == "t-prerelease":	# 10.10.0: finished, waits for the release commit
		if not args or not args[0].lstrip("Tt").isdigit():
			sys.exit("usage: master.py t-prerelease N [NOTE]")
		_submod("ledger").t_prerelease(int(args[0].lstrip("Tt")), " ".join(args[1:]))
	elif cmd == "t-postrelease":	# paused until the next release is completed
		if not args or not args[0].lstrip("Tt").isdigit():
			sys.exit("usage: master.py t-postrelease N [NOTE]")
		_submod("ledger").t_postrelease(int(args[0].lstrip("Tt")), " ".join(args[1:]))
	elif cmd == "t-block":
		on = _opt(args, "--on")
		if not on or not args or not args[0].lstrip("Tt").isdigit():
			sys.exit('usage: master.py t-block N --on "Q416,T271,version 11.5.0" [NOTE]')
		_submod("ledger").t_block(int(args[0].lstrip("Tt")), on, " ".join(args[1:]))
	elif cmd == "t-release":
		usage = "usage: master.py t-release [--project NAME | --all-projects] [--dry-run] [N[,N...]] [NOTE]"
		if _opt_value_missing(args, "--project", lambda a: not a.startswith("--")):
			sys.exit(usage + "\n  --project requires a project name")
		project = _opt(args, "--project")
		all_projects, dry_run = "--all-projects" in args, "--dry-run" in args
		if project is not None and all_projects:
			sys.exit(usage + "\n  --project and --all-projects are mutually exclusive")
		args = [a for a in args if a not in ("--all-projects", "--dry-run")]
		numbers = None
		if args and re.fullmatch(r"[Tt]?[0-9]+(,[Tt]?[0-9]+)*", args[0]):
			numbers = [int(n.lstrip("Tt")) for n in args.pop(0).split(",")]
		elif args and re.match(r"[Tt]?[0-9]+,", args[0]):
			sys.exit(usage + "\n  expected comma-separated task numbers")
		_submod("ledger").t_release(project, " ".join(args), numbers=numbers, all_projects=all_projects, dry_run=dry_run)
	elif cmd in ("t-pause", "t-resume"):
		usage = ('usage: master.py t-pause N [REASON] | t-pause --project NAME [REASON] | t-pause --unassigned [REASON]' if cmd == "t-pause"
		         else 'usage: master.py t-resume N | t-resume --project NAME | t-resume --unassigned')
		lg = _submod("ledger")
		unassigned = "--unassigned" in args
		args = [a for a in args if a != "--unassigned"]
		project = _opt(args, "--project")
		if unassigned:
			if project is not None or (args and (cmd == "t-resume" or args[0].lstrip("Tt").isdigit())):
				sys.exit(usage + "\n  --unassigned replaces N and --project")
			lg.t_pause_project(None, " ".join(args), resume=cmd == "t-resume", unassigned=True)
		elif project is not None:
			if (args and cmd == "t-resume") or (args and args[0].lstrip("Tt").isdigit()):
				sys.exit(usage + "\n  --project replaces N")
			lg.t_pause_project(project, " ".join(args), resume=cmd == "t-resume")
		elif not args or not args[0].lstrip("Tt").isdigit() or (cmd == "t-resume" and len(args) != 1):
			sys.exit(usage)
		elif cmd == "t-pause":
			lg.t_pause(int(args[0].lstrip("Tt")), " ".join(args[1:]))
		else:
			lg.t_resume(int(args[0].lstrip("Tt")))
	elif cmd == "t-amend" and len(args) >= 2 and item_number(args[0]) is not None:
		k = args.index("--") if "--" in args else len(args)	# everything after a bare "--" is literal text
		options, text = args[1:k], args[1:k] + args[k + 1:]
		if not text or "-h" in options or "--help" in options:
			sys.exit('usage: master.py t-amend N "EXTRA INSTRUCTIONS"')
		_submod("ledger").t_amend(item_number(args[0]), " ".join(text))
	elif cmd == "t-status" and len(args) >= 2:
		t_status(item_number(args[0]), " ".join(args[1:]))
	elif cmd == "t-done" and len(args) >= 2:
		literal = None
		if "--" in args:	# 10.8.1: everything after a bare "--" is result text, even if it starts with "-"
			k = args.index("--")
			literal, args = args[k + 1:], args[:k]
		auto_size = "--auto-size" in args
		args = [a for a in args if a != "--auto-size"]
		date = _opt(args, "--date")
		outcome, sup, dup = _opt(args, "--outcome"), _opt(args, "--superseded-by"), _opt(args, "--duplicate-of")	# 10.2.0
		note_opt = _opt(args, "--note")
		rest = args[1:]
		if rest and rest[0].startswith("-"):
			sys.exit('usage: master.py t-done N "RESULT" [--note TEXT] [--date YYYY-MM-DD] [--outcome O] [--superseded-by M] [--duplicate-of M] [--auto-size]\n'
			         f'  unknown flag: {rest[0]}')
		result_text = " ".join(rest + (literal or [])).strip()
		if note_opt:
			result_text = f"{result_text} — {note_opt}".strip(" —") if result_text else note_opt.strip()
		if not result_text:
			sys.exit('usage: master.py t-done N "RESULT" [--note TEXT] [--date YYYY-MM-DD] [--auto-size]\n  missing result text')
		t_done(item_number(args[0]), result_text, date, check_choice(outcome, _submod("ledger").T_OUTCOMES, "--outcome"),
		       parse_tasks(sup)[0] if sup else None, parse_tasks(dup)[0] if dup else None, auto_size=auto_size)
	elif cmd == "lock-files" and len(args) >= 2:
		sid = _opt(args, "--session")
		lock_files(args[0], args[1:], session_id=sid)
	elif cmd == "unlock-files" and len(args) >= 1:
		unlock_files(args[0], args[1:] or None)
	elif cmd == "file-locks":
		file_locks_list()
	elif cmd == "dashboard":
		dash = os.path.join(KIT_DIR, "dashboard.py")
		# 10.8.1: the one-shot mode (--json) is time-boxed ($MASTER_DASHBOARD_TIMEOUT, default 120 s) so a hung snapshot
		# cannot hold the caller's pipes forever; the server mode runs until stopped.
		one_shot = "--json" in args
		try:
			limit = float(os.environ.get("MASTER_DASHBOARD_TIMEOUT") or 120) if one_shot else None
		except ValueError:
			limit = 120.0
		try:
			rc = subprocess.run([sys.executable, "-I", dash] + args, timeout=limit,
			                    env=P.child_env(PROJECT, STATE)).returncode
		except subprocess.TimeoutExpired:
			sys.exit("dashboard: no result after %.0f s (MASTER_DASHBOARD_TIMEOUT); stopped" % limit)
		sys.exit(rc)
	elif cmd == "t-tokens":	# 10.2.0: t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]
		usage = ("usage: master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]\n"
		         "       correction: master.py t-tokens N [--agent A] --note REASON -- -TOKENS")
		literal = []
		if "--" in args:	# 10.8.1: a negative TOKENS (correction record) comes after a bare "--"
			k = args.index("--")
			literal, args = args[k + 1:], args[:k]
		kw = {k: _opt(args, "--" + k, usage=usage) for k in ("model", "agent", "kind", "note", "seconds")}
		args = args + literal
		if len(args) != 2 or args[0].startswith("-") or (args[1].startswith("-") and not literal):
			sys.stderr.write(usage + "\n  missing or wrong: %s\n" % ("N and TOKENS" if len(args) < 2 else
			                 "extra arguments " + " ".join(args[2:]) if len(args) > 2 else "a negative TOKENS goes after a bare --"))
			sys.exit(2)
		task_tokens_add(parse_tasks(args[0]), parse_count(args[1], allow_negative=bool(literal)), agent=kw["agent"], model=kw["model"], agent_kind=kw["kind"], note=kw["note"],
		                seconds=parse_seconds(kw["seconds"]) if kw["seconds"] is not None else None)
	elif cmd == "keep-list":	# 9.6.0: jobs whose work files no cleanup may delete (open questions, not installed, waiting)
		keep_list("--names" in args)
	elif cmd == "close-status" and args == ["--list"]:	# 9.6.0: every status file without a STATUS line whose work looks over
		if not close_lines(show=10 ** 6):
			print("no status file to close")
	elif cmd == "close-status" and args[:1] == ["--auto"]:	# T80
		close_auto("--dry" in args)
	elif cmd == "close-status" and args[:1] == ["--all"]:	# 9.7.0: close every --list row quiet for >= --min-hours (default 24)
		rest = [a for a in args[1:]]
		mh = 24.0
		if "--min-hours" in rest:
			i = rest.index("--min-hours")
			mh = float(rest[i + 1])
			del rest[i:i + 2]
		dry = "--dry" in rest
		rest = [a for a in rest if a != "--dry"]
		if not rest or rest[0].startswith("-"):
			sys.exit('usage: master.py close-status --all "REASON" [--min-hours H] [--dry]')
		close_all(" ".join(rest), mh, dry)
	elif cmd == "close-status" and len(args) >= 2 and not args[0].startswith("-"):	# 9.6.0: append a dated line + STATUS: DONE
		close_status(args[0], " ".join(args[1:]))
	elif cmd == "q-note" and args:	# 9.6.0: demo turn-log text: options + what OK means, e.g. q-note 12,14
		usage = "usage: master.py q-note N[,N] | q-note N --picture PATH [--picture PATH ...]"
		pictures = _picture_args(args, usage)
		if pictures:
			if len(args) != 1 or not re.fullmatch(r"[Qq]?[0-9]+", args[0]):
				sys.exit(usage)
			_submod("ledger").q_add_pictures(item_number(args[0]), pictures)
		else:
			q_note([int(x) for x in re.findall(r"\d+", " ".join(args))])
	elif cmd == "code-agents":	# 9.6.0: RUNNING agents whose status/brief names FILE... (or any source file)
		for a, k, n in code_agents(args):
			print("%s %s %s" % (a, k, ", ".join(n)))
	elif cmd == "status-all":
		if args not in ([], ["--full"]):
			sys.exit("usage: master.py status-all [--full]")
		status_all(full=bool(args))
	elif cmd == "start-load":	# 9.7.0; --agents / --days N: measured base context + hints
		start_load_report(args)
	elif cmd == "rules":	# the hard rules for one or more kinds of job (hard_rules.py)
		sys.exit(_submod("hard_rules").cli(args))
	elif cmd == "handover-age":
		a = handover_age()
		if not a:
			print("no handover file")
		else:
			handover_stale_line(always=True)
	elif cmd == "handover-refresh":
		_submod("handover").cli(args)
	elif cmd == "ci-timings-import":
		_submod("run_history").import_ci(args)
	elif cmd == "archive" and args:
		keep_dir = "--keep-dir" in args
		force = "--force" in args
		args = [a for a in args if a not in ("--keep-dir", "--force")]
		before = _opt(args, "--orphaned-before")
		archive(tuple(args), before, keep_dir=keep_dir, force=force)
	elif cmd == "fence":
		print(current_fence_token())
	elif cmd == "context-tune":	# 10.9.0
		sys.exit(context_tune_cmd(args))
	elif cmd == "compact-ready":	# 10.10.0
		sys.exit(compact_ready_cmd(args))
	elif cmd == "helper":	# 10.10.0: optional local helper LLM (helper_llm.py)
		sys.exit(_submod("helper_llm").cli(args, CONFIG, STATE, PROJECT))
	elif cmd == "archive-state":
		_submod("archiver").cli(args)
	elif cmd == "sweep-work":	# periodic clean-up of finished agents' work folders and copies (work_sweep.py)
		sys.exit(_submod("work_sweep").cli(args))
	elif cmd == "results":
		sys.exit(_submod("job_results").cli(args))
	elif cmd == "recurring":	# recurring task nudges of the task loop (recurring_nudges.py)
		sys.exit(_submod("recurring_nudges").cli(args))
	elif cmd == "maintenance":	# the periodic maintenance parts by hand (maintenance.py)
		sys.exit(_submod("maintenance").cli(args))
	elif cmd in ("heavy", "machine"):	# heavy runs and live masters of all projects on this machine (machine_runs.py)
		sys.exit(_submod("machine_runs").cli(cmd, args))
	elif cmd in ("copy", "copies", "copy-refresh", "merge-copies"):	# 10.10.0: per-agent clones and their 3-way merge (copies.py)
		sys.exit(_submod("copies").cli(cmd, args))
	elif cmd in ("agent-hook", "stop-hook"):	# hooks: fail open, always exit 0
		try:
			agent_hook() if cmd == "agent-hook" else stop_hook()
		except Exception:
			pass
		sys.exit(0)
	elif cmd == "brief" and args and not args[0].startswith("-"):
		retry = list(args)
		if PROJECTS and PROJECTS.selected:
			retry.extend(("--project", PROJECTS.selected))
		job = args.pop(0)
		reg = "--no-register" not in args
		args = [a for a in args if a != "--no-register"]
		task = _opt(args, "--task")	# 10.2.0
		model = _opt(args, "--model")
		effort = _opt(args, "--effort")
		context_limit = _opt(args, "--context-limit")
		reason = _opt(args, "--model-reason") or _opt(args, "--fable-reason")
		register_only = "--register-only" in args	# 10.10.0
		no_wd = "--no-work-dir" in args
		successor = "--continue" in args
		args = [a for a in args if a not in ("--register-only", "--no-work-dir", "--continue")]
		wd_opt = _opt(args, "--work-dir")
		write = _opt(args, "--write")
		if register_only and write:
			sys.exit("--register-only and --write exclude each other")
		if register_only and not reg:
			sys.exit("--register-only with --no-register does nothing")
		board, owner, continues = _opt(args, "--board"), _opt(args, "--from"), _opt(args, "--continues")
		provider, repo, kind = _opt(args, "--provider"), _opt(args, "--repo"), _opt(args, "--kind")
		copy = None
		if "--no-copy" in args:
			args.remove("--no-copy")
			copy = False
		if "--copy" in args:
			if copy is False:
				sys.exit("--copy and --no-copy exclude each other")
			i = args.index("--copy")
			args.pop(i)
			copy = args.pop(i) if i < len(args) and not args[i].startswith("-") else True
		if args:
			sys.exit("usage: master.py brief JOB [options] (see master.py help brief); unknown argument(s): " + " ".join(args) + "; nothing registered")
		if successor:
			if board or continues or repo or register_only or wd_opt or no_wd or copy is not None:
				sys.exit("--continue keeps the job's status file, work folder, copy and tasks: only --model, --effort, --model-reason, --provider, --kind, "
				         "--from, --task, --write, --no-register and --context-limit go with it; nothing registered")
			brief_continue(job, model, owner, reg, parse_tasks(task) if task else None, provider=provider, reason=reason, write=write, kind=kind,
			               effort=effort, context_limit=context_limit)
			return True
		brief(job, model, board, owner, reg, continues, parse_tasks(task) if task else None, provider=provider, reason=reason, repo=repo,
		      register_only=register_only, write=write, work_dir=wd_opt, no_work_dir=no_wd, kind=kind, effort=effort, context_limit=context_limit,
		      copy=copy, retry=retry)
	elif cmd in ("brief-check", "brief-launch") and args:
		job = args.pop(0)
		path = _opt(args, "--file")
		provider = _opt(args, "--provider") if cmd == "brief-launch" else None
		if args:
			sys.exit(f"unknown argument(s) for {cmd}: " + " ".join(args))
		if cmd == "brief-launch":
			brief_launch(job, path, provider)
		else:
			bpath, _, _ = brief_check(job, path)
			print(f"{rel_repo_path(bpath)}: OK (no placeholders)")
	else:
		return False
	return True
# ==== end session tooling v5 ====

