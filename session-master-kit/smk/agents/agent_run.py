"""Foreground agent jobs, loaded by master.py with the kit module bound as M."""
import argparse
import contextlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from smk.base.binding import for_master
from smk.agents import reviewers
from smk.agents import job_temps, mailbox, review_run
from smk.base import signals, timefmt
from smk.project import agent_env
from smk.search import rg_ignore
from smk.session import batching
from smk.session import identity, locking, observations, processes, running
from smk.agents import brief_files, briefs, chain, launch, registry, results, status_files, test_changes, workdirs
from smk.project import folders
from smk.providers import models as launch_modes
from smk.session import detach, home, work_zone

M = globals().get("M")	# supplied by master._submod


def _ground_rules(outputs, override, provider):
	"""Read the configured rules and leave a blank line before the brief."""
	default = Path(M.KIT_DIR) / "templates" / "agent-ground-rules.md"
	setting = override or M.CONFIG.get("agent_ground_rules", str(default))
	if setting is False:
		return b""
	if not isinstance(setting, str) or not setting.strip():
		raise ValueError("agent_ground_rules must be false or a file path")
	path = Path(M.PROJECT) / os.path.expanduser(setting)
	if path.resolve() in outputs:
		raise ValueError("agent_ground_rules file conflicts with a job output")
	rules = path.read_bytes()
	extra = "" if override or "agent_ground_rules" in M.CONFIG else provider.agent_ground_rules()
	newline = b"\r\n" if b"\r\n" in rules else b"\n"
	if extra:
		rules = rules.rstrip(b"\r\n") + newline + extra.encode("utf-8").replace(b"\n", newline)
	if rules and not rules.endswith(newline * 2):
		rules += newline if rules.endswith(newline) else newline * 2
	return rules


def _environment(root, work, index):
	"""Install both git launchers in the job folder and prepend them only to the agent's PATH."""
	guard = work / ".git-guard"
	guard.mkdir(exist_ok=True)
	script = guard / "git"
	M.P.write_atomic(str(script), (Path(M.KIT_DIR) / "git_guard.py").read_bytes())
	M.PC.apply_mode(str(script), 0o755)
	M.P.write_atomic(str(guard / "git.cmd"), b'@"%SESSION_MASTER_GUARD_PYTHON%" -I "%~dp0git" %*\r\n')
	env = M.P.child_env(root, M.STATE)
	env["SESSION_MASTER_GUARD_PYTHON"] = sys.executable
	if not M.PROJECTS:
		env["SESSION_MASTER_RAG_DIR"] = str(index)
	elif M.P.env_rag_dir():	# else each project's own folder: the agent's kit finds it like the master's
		env["SESSION_MASTER_RAG_DIR"] = M.PROJECTS.rag
	env["SMK_AGENT_WORK"] = str(work)
	env["SMK_AGENT_RUN_TOKEN"] = os.urandom(16).hex()
	env["PATH"] = str(guard) + os.pathsep + env.get("PATH", "")
	return env


def _record(job, fields, reopen=False, new_run=None, expected_run=None, adopt=False):
	"""Update the same run under the registry lock and reopen its status for a successor. ADOPT: nobody asked for the ID
	NEW_RUN, so a registration that was never started keeps its own."""
	with open(M.GUARD, "a+") as guard:
		if new_run:	# a start waits out a busy lock
			locking.start_retry(M.lock_ex, guard)
		else:
			M.lock_ex(guard)
		rows = M.read_procs()
		entry = next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("agent") == job), None)
		if entry is None or (expected_run is not None and entry.get("run_id") != expected_run):
			raise ValueError(f"agent record for {job} changed during the run")
		held = registry.unstarted_run(entry) if adopt and entry.get("project_id") == fields.get("project_id", entry.get("project_id")) else None
		new_run = held or new_run
		if new_run and (any(item.get("run_id") == new_run for item in rows if item is not entry)
		                or entry.get("external") and not entry.get("done")):
			raise ValueError("conflicting run ID or external registration")
		if reopen:
			path = Path(M.status_abspath(dict(entry, status=fields.get("status") or entry.get("status")), strict=True) or Path(fields["work_dir"]) / "status.md")
			status_files.registered_status(path, entry)
			last = M.PC.latest_agent_status(path, decorated=True) or ""
			if (fields.get("job_kind") != "sweep" or path.exists()) and not last.endswith("Follow-up started."):
				M._append_agent_restart(path, entry)
			fields["status"] = str(path)
			for key in list(entry):
				if key.startswith("done") or key in ("ended", "final", "outcome", "orphaned", "archived", "finished", "finished_tokens",
				                                      "announced", "reported", "reporting", "held", "held_status", "released", "manual_devices", "wake"):
					del entry[key]
		if new_run:
			pid = M.session_pid()
			for key in ("worker_seconds", "worker_tokens", "first_request", "model_id", "pending_history", "external"):
				entry.pop(key, None)
			entry.update(added=timefmt.format_local(), run_id=new_run,
			             pid=pid, lstart=M.proc_start_time(pid))
		entry.update(fields)
		model = entry.get("observed_model") or entry.get("requested_model")
		if model and entry.get("what"):
			entry["what"] = re.sub(r"(registered by master\.py brief, model )[^()]+\)",
			                       lambda match: match[1] + model + ")", entry["what"])
		M.write_procs(rows)
		if new_run or fields.get("worker_pid"):
			locking.start_retry(registry.observe_run, entry, rows)
		return entry


def _history_contains(run):
	"""Resolve an interrupted append before retrying it under the registry guard."""
	try:
		with (Path(M.STATE) / "agent-runs.jsonl").open("rb") as history:
			key = json.dumps(run).encode()
			for line in history:
				if key in line:
					for _, row, _ in M.PC.state_files().parse_jsonl(line, M.PC.state_files().is_object, "replace"):
						if row and row.get("run_id") == run:
							return True
	except FileNotFoundError:
		pass
	return False


def _publish(entry, mirror=None, recovering=False):
	"""Persist the pending registry receipt before releasing this launch."""
	row = entry["pending_history"]
	history = Path(M.STATE) / "agent-runs.jsonl"
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		from smk.agents import agent_messages
		current = for_master(agent_messages, M._submod)._entry(entry["agent"]) or {}
		if row.get("run_id") != entry["run_id"] or current.get("run_id") != entry["run_id"]:
			raise ValueError("pending history does not match the current run")
		saved = registry.observe_run(current, M.read_procs(), ended=True)
		if not recovering or not _history_contains(row["run_id"]):
			M.PC.state_files().append_jsonl(history, [row], fsync=True)
		if mirror and mirror.resolve() != history.resolve():
			M.PC.state_files().append_jsonl(mirror, [row], fsync=True)
	test_changes.report(current, row)
	try:	# also for a run whose launcher died before this step: a change which is on the list already is not added twice
		from smk.upkeep import batch
		batch.job_ended(row, current.get("status") and os.path.join(current.get("status_base") or M.PROJECT, current["status"]))
	except Exception as ex:	# the run is recorded; only the list misses it
		print("batch: %s is not on the list: %s (`master.py batch add %s`)" % (row.get("job"), ex, row.get("job")), file=sys.stderr)
	if saved.get("tokens"):
		from smk.ledger import field_cmds
		charge = saved["tokens"][0]
		field_cmds.tokens_saved(saved["tokens"], saved["events"], current["agent"], charge.get("model"),
		                         charge.get("model_id"), charge.get("agent_kind"), None, current["run_id"])


def _interrupted(entry, rc, seconds=None):
	"""Save a terminal receipt even when the adapter never returned its statistics."""
	now = time.time()
	row = dict(job=entry["agent"], run_id=entry["run_id"], ended=timefmt.format_utc(now),
	           owner=entry.get("owner"), tasks=entry.get("tasks", []), project_id=entry.get("project_id", "home"),
	           kind=entry.get("job_kind"), provider=entry.get("provider"), session=entry.get("agent_id"),
	           model=entry.get("observed_model") or entry.get("requested_model"), effort=entry.get("observed_effort"),
	           seconds=seconds, tokens=None, exit=rc, status="INTERRUPTED", follow_up=entry["agent_run"].get("follow_up", False))
	return _record(entry["agent"], dict(worker_exit=now, worker_rc=rc, worker_seconds=seconds, pending_history=row),
	               expected_run=entry["run_id"])


def _recover(job):
	"""Under the job lock, refuse live or unverifiable workers and finish a dead launch once."""
	status, rows, _ = M.PC.state_files().load_json(running.PROCS, list)
	if status not in ("ok", "missing") or any(not isinstance(row, dict) for row in rows or []):
		raise ValueError("cannot verify process registry")
	entries = [row for row in rows or [] if row.get("kind") == "agent" and row.get("agent") == job]
	if len(entries) > 1:
		raise ValueError(f"ambiguous registration for {job}")
	entry = entries[0] if entries else {}
	if entry.get("external") and not entry.get("done"):
		raise ValueError(f"{job} belongs to an external run")
	if not entry.get("agent_run") or not (entry.get("launcher_pid") or entry.get("pending_history") or
	                                     (entry.get("worker_pid") and not entry.get("worker_exit"))):
		return
	run = entry.get("run_id")
	if not run or (entry.get("launcher_pid") and processes.identity_state(
	        entry["launcher_pid"], entry.get("launcher_lstart")) != "dead"):
		raise ValueError(f"cannot confirm previous launcher stopped for {job}")
	if not entry.get("worker_exit"):
		pid = entry.get("worker_pid")
		if pid is not None and (processes.identity_state(pid, entry.get("worker_lstart")) != "dead"
		                        or not M.PC.group_gone(pid)):
			raise ValueError(f"cannot confirm previous worker group stopped for {job}")
		entry = _interrupted(entry, 1)
	if entry.get("pending_history"):
		_publish(entry, recovering=True)
	_record(job, dict(launcher_pid=None, pending_history=None), expected_run=run)


def _startup_lines(log, proc, deadline, stop):
	"""Bound the header independently of the job, including unterminated lines."""
	while True:
		stop()
		running = proc.poll() is None
		if running and time.monotonic() >= deadline:
			raise subprocess.TimeoutExpired(proc.args, 0)
		start = log.tell()
		line = log.readline(65537 - start)
		if log.tell() > 65536:
			raise ValueError("provider startup header exceeds 64 KiB")
		if line.endswith(b"\n") or (line and not running):
			yield line.decode("utf-8", "replace")
		elif not running:
			return
		else:
			log.seek(start)
			time.sleep(0.05)


def _run_stats(provider, log):
	"""Count commands and searches in this invocation's log using the index usage classifier."""
	from smk.search import index_use
	count_call = for_master(index_use, M._submod).count_call
	counts = dict(cli=0, mcp=0, greps=0, whole_reads=0)
	commands = line_reads = 0
	with log.open(encoding="utf-8", errors="replace") as lines:
		tokens = provider.agent_tokens(lines)
		lines.seek(0)
		for tool, args in provider.agent_calls(lines):
			commands += tool == "Bash"
			line_reads += "sed -n" in args.get("command", "")
			count_call(counts, tool, args)
		lines.seek(0)
		return dict(provider.agent_metrics(lines), tokens=tokens, commands=commands, line_reads=line_reads,
		            index_searches=counts["cli"] + counts["mcp"], greps=counts["greps"])


def _with_compact(provider, args, assigned, model):
	"""Put the host's per-run compaction setting (claude --autocompact, codex -c) after the command words: the host compacts at the
	job's hard limit + HOST_MARGIN, the assigned limit (brief, agent-add, inherited by follow-ups) or the provider's sub-agent limit."""
	tokens = M.P.safe_int((assigned or {}).get("tokens"), 0) if isinstance(assigned, dict) else 0
	if tokens <= 0:
		tokens = M.P.role_limit(provider.NAME, "agent", M.CONFIG, M.P.saved_settings(M.STATE, M.CONFIG), model)["tokens"]
	extra = provider.agent_compact_args(tokens, model)
	at = 2 if len(args) > 1 and args[1] == "exec" else 1
	return args[:at] + extra + args[at:] if extra else args


def _launch_selection(opts, provider, brief, registered, kind):
	"""Resolve explicit launch options, a matching brief, and applicable tier defaults in that order."""
	pid = provider.NAME
	settings = M.P.saved_settings(M.STATE, M.CONFIG)
	brief_model, brief_effort = None, None
	if registered.get("brief_model") and registered.get("provider") in (None, pid) and (
	        not registered.get("agent_run") or registered.get("brief_effort") is not None):
		brief_model, brief_effort = registered["brief_model"], registered.get("brief_effort")
	# A prior run may have recorded only the model. An empty effort still means explicit Auto.
	if brief_effort is None:
		text = brief.decode("utf-8-sig", errors="replace")
		line = M.BRIEF_MODEL_LINE.search(text)
		if line:
			model = line[1].split()[0]
			if provider.AGENT_OPT_IN or M.P.infer_provider_from_model(model) in (None, pid):
				hint = M.BRIEF_EFFORT_LINE.match(text, line.end() + 1)
				brief_model, brief_effort = model, hint[1] if hint else ""
	requested = opts.model or launch.kind_tier(kind, M.CONFIG)
	notes = []	# why the effort of a job kind is what it is
	model = brief_model if brief_model and not opts.model else M.P.resolve_model_tier(requested, pid, M.CONFIG, settings)
	if opts.effort is not None or model == brief_model:
		effort = M.P.validate_effort(pid, model, opts.effort if opts.effort is not None else brief_effort)
	else:
		effort = launch.kind_effort(pid, kind or "code", M.CONFIG, notes)
		if effort:
			effort = M.P.validate_effort(pid, model, effort)
		else:
			effort = M.P.model_tier_efforts(M.CONFIG, settings).get(pid, {}).get(requested.strip().lower(), "")
	from smk.agents import agent_context
	if opts.effort is None and for_master(agent_context, M._submod).is_review(kind):
		about = []
		reviews = launch.kind_effort(pid, "review", M.CONFIG, about)	# the setting of reviews beats the tier's effort, also of a brief
		tiers = M.P.model_tier_efforts(M.CONFIG, settings).get(pid, {})
		usual = {effort for tier, effort in tiers.items()
		         if tier == requested.strip().lower() or M.P.resolve_model_tier(tier, pid, M.CONFIG, settings) == model}
		if reviews and (not brief_effort or brief_effort in usual):
			effort = M.P.validate_effort(pid, model, reviews)
			notes = about
	if notes:
		print(f"agent-run: {opts.job}: {notes[-1]}", file=sys.stderr)
	return (model if opts.model or brief_model or effort or kind or provider.AGENT_REQUIRES_STATUS else None), effort


def _runtime_seconds(opts, provider):
	"""Validate the job limit separately from the startup timeout."""
	if opts.no_runtime_limit:
		if provider.AGENT_DEFAULT_MINUTES is not None:
			raise ValueError(f"--no-runtime-limit is not supported for {provider.NAME}")
		return math.inf
	if opts.limit is None:
		minutes = provider.AGENT_DEFAULT_MINUTES
		return math.inf if minutes is None else minutes * 60
	if not math.isfinite(opts.limit * 60) or opts.limit <= 0:
		raise ValueError("--limit requires a positive number of minutes")
	return opts.limit * 60


def _review_provider(opts, entry, asked):
	"""-> the provider of a review without --provider while only some providers are ticked for reviews (that of --model, else one with
	allowance left); else None."""
	from smk.agents import agent_context
	is_review = for_master(agent_context, M._submod).is_review
	kind = opts.kind or entry.get("job_kind")
	if not is_review(kind) and not opts.kind:
		kind = briefs._launch_kinds(asked.decode("utf-8-sig", errors="replace"))
	if not is_review(kind) or reviewers.reviewers() is None:
		return None
	return M.P.infer_provider_from_model(opts.model or "") or reviewers.pick()


def _context_option(opts, provider, model):
	"""-> {"tokens", "reason"} of --context-limit, else None."""
	from smk.agents import agent_context
	value = for_master(agent_context, M._submod).manual_limit(opts.context_limit)
	if value is None:
		return None
	tokens, reason = M.P.parse_context_limit(value, provider.NAME, model, M.CONFIG, M.P.saved_settings(M.STATE, M.CONFIG))
	return {"tokens": tokens, "reason": reason}


def _run(opts, queued=(), dry=False):
	"""Run one invocation using the original session and launch options for any follow-up. DRY: only the checks before a start."""
	from smk.agents import agent_messages
	messages = for_master(agent_messages, M._submod)
	entry = messages._entry(opts.job) or {}
	follow_up = opts.follow_up or bool(queued)
	source_run = queued[0]["run_id"] if queued else None
	if source_run and (source_run != entry.get("run_id") or entry.get("launcher_pid") != os.getpid() or entry.get("archived")):
		raise ValueError(f"agent record for {opts.job} changed before the follow-up")
	previous = entry.get("agent_run") if follow_up else None
	# the brief file is read once; a resume with queued messages needs it only to judge a review, so it may be gone
	source = opts.brief.expanduser()
	held = source.read_bytes() if source.is_file() else None	# a missing file is reported after the other checks
	name = previous["provider"] if previous else opts.provider or _review_provider(opts, entry, held or b"") or next(
		(p.NAME for p in M.P.iter_providers() if p.AGENT_DEFAULT), None)
	provider = M.P.get_provider(M.P.canonical_provider(name))
	if not provider:
		raise ValueError(f"unknown provider: {name}")
	if provider.AGENT_STARTUP not in ("header", "response"):
		raise ValueError(f"{provider.NAME}: agent jobs not supported")
	if opts.provider and M.P.canonical_provider(opts.provider) != provider.NAME:
		raise ValueError("provider conflicts with saved session")
	cache = Path(workdirs.agents_folder())
	work = Path(entry.get("work_dir") or opts.work_dir or cache / opts.job).expanduser().absolute()
	if previous:
		work = Path(previous["work"])
	if opts.work_dir and opts.work_dir.expanduser().resolve() != work.resolve():
		raise ValueError("work directory conflicts with registered job")
	saved = entry
	if follow_up and not previous:
		if not (opts.provider and opts.work_dir and provider.AGENT_SESSION_KEY):
			raise ValueError(f"no earlier run of {opts.job}")
		saved = launch.import_session(provider, work)
	session = saved.get("agent_id") if follow_up else None
	if session and not identity.normalize_session_id(session):
		raise ValueError("invalid saved session id")
	if follow_up and not session:
		raise ValueError(f"the earlier run of {opts.job} has no session id")
	from smk.usage import provider_quota
	warning = for_master(provider_quota, M._submod).login_warning(M.STATE, provider.NAME)
	if warning:
		raise ValueError(f"{provider.NAME}: {warning}")
	runtime = _runtime_seconds(opts, provider)
	tasks = launch.tasks_for(opts.job, opts.task, entry, follow_up)
	# --task tells the project of an entry that does not say it
	registered = M.entry_key(entry if entry.get("tasks") or entry.get("status_base") else dict(entry, tasks=tasks)) if entry else None
	key = M.project_for_tasks(tasks, registered)
	if registered not in (None, key):
		raise ValueError("task assignment conflicts with registered project")
	if M.PROJECTS and M.PROJECTS.selected and key != M.PROJECTS.selected:
		raise ValueError("project conflicts with registered job")
	target = M.PROJECTS.folder(key) if M.PROJECTS else M.PROJECT
	if not (entry.get("work_dir") or opts.work_dir or previous or follow_up):
		work = Path(workdirs.job_folder(opts.job, key)).absolute()	# a new job: .smk/agents of its project
	if str(work) != (entry.get("agent_run") or {}).get("work"):	# a job that ran before stays where it is
		work_zone.require(str(work), "agent-run: work folder", old_jobs=True)
	saved_root = (previous or saved).get("root") if follow_up else None
	if saved_root and M.PROJECTS and key != "home" and Path(saved_root).resolve() == Path(M.PROJECTS.folder("home")).resolve():
		saved_root = None	# the job moved with its project: it resumes in that project's folder
	root = Path(saved_root or opts.root or entry.get("status_root") or os.environ.get("AGENT_ROOT") or target).expanduser().absolute()
	copy = workdirs.in_own_work(str(root), opts.job)	# of an added project
	if M.PROJECTS and (M.PROJECTS.of(str(root)) or "home") != key and not copy:
		raise ValueError("working directory conflicts with registered project")
	if entry.get("status_root") and Path(entry["status_root"]).resolve() != root.resolve():
		raise ValueError("working directory conflicts with registered status file")
	if not root.is_dir():
		raise ValueError(f"no working directory: {root}")
	asked = held if held is not None else b"" if queued else opts.brief.expanduser().read_bytes()
	brief = "\n\n".join(row["text"] for row in queued).encode("utf-8") if queued else asked
	assignment = brief	# without the project's instructions and the rules line that are put before it
	if not queued and not getattr(opts, "follow_up", False):	# before anything is spent; the file as written, without the added lines
		from smk.agents import prompt_order
		refusal, hint = prompt_order.check(brief.decode("utf-8-sig", errors="replace"), opts.job)
		if refusal:
			raise ValueError(refusal)
		if hint:
			print("agent-run: " + hint, file=sys.stderr)
	index = Path(folders.index_folder(str(M.REPO), str(M.STATE))).expanduser().absolute()
	if M.PROJECTS:
		index = Path(M.PROJECTS.index(key))
		owner = M.PROJECTS.of(str(work))	# an added project holds work folders below its .smk/agents only
		if owner not in (None, "home") and not (owner == key and workdirs.in_own_work(str(work / "prompt.md"), opts.job)):
			raise ValueError("work folder inside added project")
		if key != "home":
			plain = M.PROJECTS.instructions(key).encode()
			header = M.PROJECTS.instructions(key, str(root)).encode() if copy else plain
			if not brief.startswith(header):
				brief = header + brief.removeprefix(plain)
	text = brief.decode("utf-8-sig", errors="replace")
	named = status_files.status_res()[0].findall(text.replace(os.sep, "/")) if not previous else []
	status = status_files.clean_status_path(entry.get("status"))
	status_root = root if root != Path(target) else None

	def located(path):
		"""Absolute path of the status file PATH of this job, for a registered one as its entry names files."""
		if path and entry.get("status"):
			return M.status_abspath(dict(entry, status=path, tasks=entry.get("tasks") or tasks), strict=True)
		return M.status_abspath(path)

	status = status_files.copy_status_path(opts.job, status_root, status, key) or status
	if opts.status:
		requested = status_files.copy_status_path(opts.job, status_root, opts.status, key) or str(opts.status.absolute())
		if status and Path(located(status)).resolve() != Path(requested).resolve():
			raise ValueError("status file conflicts with registered job")
		status = requested
	from_brief = named and not status
	for path in named:
		declared = status_files.copy_status_path(opts.job, status_root, path, key) or path
		if status and Path(located(status)).resolve() != Path(located(declared)).resolve():
			raise ValueError("brief status file conflicts with registered job or --status")
		status = status or declared
	if not status and (provider.AGENT_REQUIRES_STATUS or status_root):
		status = status_files.default_status(opts.job, key, copy=bool(status_root))
	copied = status_files.copy_status_path(opts.job, status_root, status, key)
	status = copied or status
	if from_brief and not copied:
		status_dir = Path(M.status_dir(key)).resolve()
		if Path(status_files.validate_status(status, opts.job, key) if key != "home" else M.status_abspath(status)).resolve().parent != status_dir:
			raise ValueError("brief status file is outside the configured status directory")
	if status and not copied and not entry.get("status"):
		status = status_files.validate_status(status, opts.job, key)
	launch.check_copy(text, target, root, work, index, located(status), opts.job, key)
	prompt = provider.agent_prompt(work)
	report = work / "report.md"
	final = work / "final.md"	# the closing message of the provider; report.md may be written by the job itself
	recovered = provider.agent_recover_launch(work) if follow_up else {}
	chosen, reason = None, ""
	from smk.agents import agent_context
	from smk.agents import hard_rules
	context_of = for_master(agent_context, M._submod)
	if follow_up:
		kind = saved.get("job_kind") or entry.get("job_kind")
		model = saved.get("observed_model") or saved.get("requested_model")
		effort = saved.get("observed_effort")
		if not previous:
			if not model:
				settings = M.P.saved_settings(M.STATE, M.CONFIG)
				model = M.P.resolve_model_tier(launch.kind_tier(kind, M.CONFIG), provider.NAME, M.CONFIG, settings)
			effort = M.P.validate_effort(provider.NAME, model, effort)
		chosen = _context_option(opts, provider, model)
		if chosen and context_of.is_review(kind):
			chosen = context_of.review_limit(provider.NAME, model, (chosen["tokens"], chosen["reason"]), why=opts.context_reason)
		reason = " ".join((opts.model_reason or "").split())
	else:
		brief_text = brief.decode("utf-8-sig", errors="replace")
		kind = opts.kind or (None if entry.get("agent_run") else entry.get("job_kind"))
		if not opts.kind and context_of.is_review(briefs._launch_kinds(brief_text)):	# `brief --kind code,review` registers the first kind only
			kind = "review"
		model, effort = _launch_selection(opts, provider, brief, entry, kind)
		chosen = _context_option(opts, provider, model)
		if context_of.is_review(kind):
			refused = review_run.single_refusal(key, brief_text)
			if refused:
				raise ValueError(refused)
			held = M.P.brief_context_limit(brief_text) or entry.get("context_limit")
			chosen = context_of.review_limit(provider.NAME, model, chosen and (chosen["tokens"], chosen["reason"]), held,
			                                 opts.context_reason) or None
		if chosen:
			launch_text, limit = briefs._brief_context_text(brief_text, provider.NAME, model, chosen), chosen
		else:
			launch_text, limit = M._brief_run_context(brief_text, provider.NAME, model, entry.get("context_limit"))
		line = M.BRIEF_MODEL_LINE.search(brief_text)
		reason, tier = launch.model_reason(provider.NAME, model, opts.model, opts.model_reason, line[1] if line else "")
		if tier and not limit:
			raise ValueError(M.P.context_limit_missing(provider.NAME, model, tier))
		if launch_text != brief_text:
			brief = launch_text.encode("utf-8")
		rules_module = for_master(hard_rules, M._submod)
		line = rules_module.launch_line(brief.decode("utf-8-sig", errors="replace"), key, opts.rules, rules_module.task_texts(tasks))
		brief = line.encode("utf-8") + brief
	brief_text = "" if follow_up else brief.decode("utf-8-sig", errors="replace")
	if not kind:
		from smk.usage import agent_metadata
		_, _, kind = for_master(agent_metadata, M._submod).Sources().resolve(
			dict(agent=opts.job, provider=provider.NAME, model=model), entry, prompt=brief_text, use_transcript=False)
	kind = kind or "code"
	if follow_up:
		length, why = entry.get("length") or (previous or {}).get("length") or "long", "kept from the earlier run"
	else:
		# the kind the caller or the brief named; a guessed one counts as unknown
		named = opts.kind or briefs._launch_kinds(brief_text) or entry.get("job_kind")
		length, why = launch_modes.job_length(opts.length or entry.get("length"), named)
		if not opts.length and entry.get("length"):
			why = "registered for this job"
	reviewers.check(kind, provider.NAME, model)
	if not follow_up:
		reviewers.name_warning(opts.job, kind)
	launch.check_model(provider.NAME, kind, model)
	config = {"agent_sandbox": {provider.NAME: previous["sandbox"]}} if previous else M.CONFIG
	sandbox = provider.agent_sandbox(config, opts.workspace)
	config = dict(config, agent_sandbox={provider.NAME: sandbox})
	# A follow-up keeps the start options of the first part; runs saved without them started normally.
	if follow_up:
		start = previous["start"] if previous and "start" in previous else recovered.get("start")
	else:
		start = provider.agent_start(M.CONFIG, str(root), opts.with_tools, opts.with_mcp, opts.full)
	args = provider.agent_command(config, str(root), str(work), str(index), str(final), model, None if follow_up else effort)
	assigned = chosen or (None if follow_up else limit) or entry.get("context_limit") or (saved or {}).get("context_limit")
	if not assigned and recovered.get("context_limit"):
		assigned = {"tokens": recovered["context_limit"], "reason": "earlier run"}
	args = _with_compact(provider, args, assigned, model)
	if opts.provider_arg:
		args = provider.agent_extra(args, opts.provider_arg)
	if session:
		args = provider.agent_resume(args, session, effort)
	executable = provider.agent_executable(args[0])
	if not executable:
		raise ValueError(f"{args[0]} not found on PATH")
	log = work / (args[0] + ".log")
	if provider.AGENT_KEEPS_LOGS:
		M.PC.checked_write_path(log)
	outputs = {p.resolve() for p in (prompt, report, final, log)}
	outputs.update((work / name).resolve() for name in provider.AGENT_OUTPUTS)
	if follow_up or status:
		status_path = Path(located(status) or work / "status.md").resolve()
		if status_path in outputs:
			raise ValueError("status file conflicts with a job output")
		outputs.add(status_path)
	if opts.runs_log:
		if opts.runs_log.resolve() in outputs:
			raise ValueError("runs log conflicts with a job output")
		outputs.add(opts.runs_log.resolve())
	if not queued and opts.brief.expanduser().resolve() in outputs:
		raise ValueError("brief file conflicts with a job output")
	rules = b"" if follow_up else _ground_rules(outputs, opts.ground_rules, provider)
	reviewing = context_of.is_review(kind)
	if reviewing and not follow_up and review_run.BRIEF_LINE not in brief.decode("utf-8-sig", errors="replace"):
		rules += review_run.BRIEF_LINE.encode("utf-8") + b"\n\n"
	mail = mailbox.instructions(provider, opts.job, root) if rules else b""	# names the job: after the standing text and the brief
	before = launch.check_quota(provider.NAME)
	args = provider.agent_plan_args(args, before)
	if dry:
		return None
	work.mkdir(parents=True, exist_ok=True)
	faults = review_run.prepare(work, follow_up) if reviewing else None
	index.mkdir(parents=True, exist_ok=True)
	args = provider.agent_start_args(args, start, str(root), str(work))
	if provider.AGENT_MAIL:
		box = mailbox.prepare(work)
		args = provider.agent_mail_args(args, box, mailbox.hook_command(box, provider.NAME))
	fixed, excludes = "", []
	if provider.AGENT_FIXED_PROMPT:
		from smk.session import handover as handovers
		handover = handovers.HANDOVER
		if M.PROJECTS:
			handover = M.PROJECTS.rows[key].get("handover", handover if key == "home" else "docs/handover.md")
		base = str(root) if copy or not M.PROJECTS else str(target)
		fixed, excludes = for_master(hard_rules, M._submod).fixed_part(key, kind, base, handover)
	if M.PROJECTS and key != "home":
		base = str(root) if copy else str(target)
		args = provider.agent_project_settings(
			args, str(root), str(work), str(M.PROJECTS.folder("home")),
			[] if fixed else [os.path.join(base, name) for name in M.PROJECTS.rows[key].get("rules", ["AGENTS.md"])],
			(start or {}).get("mcp") or ())
		excludes = []	# the project's settings, and with them its instruction files, are not loaded
	if fixed:
		args = provider.agent_fixed_prompt(args, str(work), fixed, excludes)
		from smk.agents import prompt_order
		note = prompt_order.changed(M.STATE, "|".join((key, kind, provider.NAME, str(model))), fixed, M.P.write_atomic)
		if note:
			print("agent-run: " + note, file=sys.stderr)
	if status:
		Path(M.PC.checked_write_path(located(status))).parent.mkdir(parents=True, exist_ok=True)
	# Never overwrite an earlier report if its results could not be saved.
	from smk.agents import job_results
	for_master(job_results, M._submod).keep_run(opts.job, work)
	env = provider.agent_environment(_environment(root, work, index), M.CONFIG)
	env, left = agent_env.clean(env, provider.SIGN_IN_ENVS + agent_env.allowed(M.CONFIG, M.PROJECTS, key))
	env, cache_choice = provider.agent_cache_environment(env, length, root, args)
	print(f"agent-run: {opts.job}: {length} job ({why})" + (f", {cache_choice}" if cache_choice else ""), file=sys.stderr)
	if M.PROJECTS:
		env["SESSION_MASTER_PROJECT_ID"] = key
	named = [str(located(status))] if status else []
	named += provider.agent_writable_files(assignment.decode("utf-8-sig", errors="replace"), str(root), str(work), opts.job, brief_files.writable_files)
	named = list(dict.fromkeys(named + list((previous or {}).get("may_write") or ())))	# a follow-up adds to what the first brief named
	env.update({work_zone.WORK_ENV: str(work), work_zone.FILES_ENV: os.pathsep.join(named)})
	folder = str(M.PROJECTS.folder(key) if M.PROJECTS else M.REPO)
	rg_ignore.agent_env(env, folder, str(work), str(root))
	temp = job_temps.place(str(work), folder, opts.job)
	if os.path.lexists(temp) and entry.get("temp") != temp:
		temp = None	# not made by a run of this job: it is used, but agent-done leaves it
	for name in (review_run.FAULTS_ENV, review_run.LIMIT_ENV):
		env.pop(name, None)	# a review's own, never inherited
	if faults:
		env.update({review_run.FAULTS_ENV: str(faults), review_run.LIMIT_ENV: str(M.P.safe_int((assigned or {}).get("tokens"), 0))})
	try:
		env.update(job_temps.environment(str(work), folder, opts.job, env))
	except OSError:
		temp = None	# the system temp folder, as inherited
	pid = M.session_pid()
	owner = entry.get("owner") or (M.session_owner_name(pid) if pid else "master")
	if not entry:
		entry = M.agent_add(owner, opts.job, f"foreground agent {opts.job}", status, tasks=tasks,
		                    quiet=True, work_dir=str(work), provider=provider.NAME, model=model, job_kind=kind, prompt=brief_text, status_root=status_root or M.REPO)
	details = dict(provider=provider.NAME, root=str(root), work=str(work), index=str(index), sandbox=sandbox,
	               startup=provider.AGENT_STARTUP, follow_up=follow_up, start=start, length=length, may_write=named)
	context = {"context_limit": limit} if not follow_up and (limit or entry.get("context_limit")) else {}
	if follow_up and (chosen or assigned and not entry.get("context_limit")):
		context["context_limit"] = assigned
	if reason:
		context["model_reason"] = reason
	if getattr(opts, "wake", None):
		context["wake"] = opts.wake
	if detach.detached() or entry.get("detached"):
		context["detached"] = detach.detached()	# the listener reports the end of a detached run
	if copied:
		context["status_root"] = str(root)
	if M.PROJECTS:
		context["project_id"] = key
	context["temp"] = temp
	context["mail_run"] = mailbox.run_of(box) if provider.AGENT_MAIL else None	# the messages of this run carry it
	run = _record(opts.job, dict(agent_run=details, owner=owner, tasks=tasks, status=status, worker_rc=None, provider=provider.NAME, work_dir=str(work), log=str(log),
	                            agent_id=session, requested_model=model, observed_model=model if follow_up or provider.AGENT_REQUIRES_STATUS else None,
	                            launcher_pid=os.getpid(), followups=True, launcher_lstart=M.proc_start_time(os.getpid()),
	                            worker_pid=None, worker_lstart=None, worker_exit=None, followup_from=source_run,
	                            observed_effort=effort, launch_effort=effort, job_kind=kind, length=length, **context),
	              reopen=follow_up or bool(entry.get("agent_run") or entry.get("done") or (entry and status_files.status_final(located(status)))),
	              new_run=(opts.run_id if not queued else None) or os.urandom(12).hex(),
	              expected_run=entry.get("run_id"), adopt=not opts.run_id)["run_id"]
	opts.claim = run
	if temp:
		os.makedirs(temp, exist_ok=True)	# until the record above, agent-done of the run before could remove it
	started = opts.started = time.monotonic()
	env["SESSION_MASTER_RUN_ID"] = run
	if provider.AGENT_KEEPS_LOGS and log.is_file():
		# The bounded report archive can skip logs. Keep prior runs outside its *.log selection.
		fd, saved_log = tempfile.mkstemp(dir=work, prefix=log.name + ".")
		os.close(fd)
		try:
			M.PC.replace_atomic(log, saved_log)
		except OSError:
			os.unlink(saved_log)
			raise
	M.P.write_atomic(str(prompt), rules + brief + (b"\n\n" + mail if mail else b""))
	test_changes.keep_brief(work, brief.decode("utf-8-sig", errors="replace"))
	# Only a copy of the last closing message can be discarded on a manual follow-up.
	keep_report = queued or (follow_up and report.is_file() and (not final.is_file() or report.read_bytes() != final.read_bytes()))
	for path in (final,) if keep_report else (report, final):
		if provider.AGENT_REQUIRES_STATUS:
			if path.is_file():
				path.replace(work / (path.stem + "-" + os.urandom(6).hex() + ".md"))
		else:
			M.P.write_atomic(str(path), b"")
	M.P.write_atomic(str(log), agent_env.note(left).encode() if left else b"")	# the workers append
	env.update(SMK_AGENT_JOB=opts.job, SMK_AGENT_RUN=run)
	M.PC.lower_priority()
	deadline = started + runtime
	command = [os.path.abspath(executable), *args[1:]]

	def record(**fields):
		"""Bind each worker and every observation to the current invocation."""
		pid = fields.get("worker_pid")
		if pid:
			opts.beats.close()
			try:
				fields["worker_lstart"] = identity.process_identity(pid, "worker", M.PROJECT)["lstart"]
			except OSError:
				# A short-lived child may already have exited. Retain its PID for group recovery.
				fields["worker_lstart"] = None
		entry = _record(opts.job, fields, expected_run=run)
		if pid and identity.identity_state(pid, entry["worker_lstart"]) == "alive":
			opts.beats.enter_context(observations.pulse(M.STATE, opts.job, run, "beat", worker_pid=entry["worker_pid"]))
			signals.emit("worker_started", agent=opts.job, tasks=tasks, run_id=run)

	opts.stop()
	if provider.AGENT_STARTUP == "response":
		rc, observed, stats = provider.run_agent(command, root, env, prompt, final, log, located(status),
		                                         kind, session, record, deadline, launch.check_quota, opts.stop)
		if "tokens" not in stats:
			stats = dict(_run_stats(provider, log), **stats)
		provider.agent_quota(stats, before, "before")
	else:
		observed = {}
		startup = min(deadline, started + opts.startup_timeout)
		with prompt.open("rb") as src, log.open("ab") as out, log.open("rb") as tail:
			try:
				with M.PC.owned_process(command, cwd=root, env=env, stdin=src, stdout=out, stderr=subprocess.STDOUT) as proc:
					record(worker_pid=proc.pid)
					observed = provider.agent_startup(_startup_lines(tail, proc, startup, opts.stop))
					observed.pop("root", None)
					if session and observed.get("agent_id", session) != session:
						print(f"{args[0]}: provider reported a different session on resume", file=sys.stderr)
						observed = {}
						rc = 1
					else:
						if not model and observed.get("observed_model"):
							observed["requested_model"] = observed["observed_model"]
						if observed:
							record(**observed)
						rc = M.PC.exit_code(M.PC.wait_worker(proc, deadline, opts.stop))	# a signal: 128 + N, as the queue reads it
			except subprocess.TimeoutExpired:
				print(f"{args[0]}: time limit reached, worker exited", file=sys.stderr)
				rc = 124
		stats = _run_stats(provider, log)
		stats["status"] = "TIMEOUT" if rc == 124 else "FAILED" if rc else "SUCCESS"
	first = provider.agent_first_request(log)
	if first:
		from smk.agents import prompt_order
		record(first_request=first)
		if not follow_up and model:	# a follow-up reads its own session from the cache, and each model has a cache of its own
			note = prompt_order.first_request(M.STATE, "|".join((key, kind, provider.NAME, str(model))), first["written"], first["read"],
			                                  M.P.write_atomic)
			if note:
				print("agent-run: " + note, file=sys.stderr)
	opts.stop()
	_settle_report(report, final)
	seconds = round(time.monotonic() - started, 3)
	tokens = stats["tokens"]
	exit_time = time.time()
	if provider.AGENT_STARTUP == "response":
		provider.agent_quota(stats, launch.quota_snapshot(provider.NAME), "after")
	row = dict(stats, ended=timefmt.format_utc(exit_time), run_id=run, owner=owner, tasks=tasks, project_id=key, job=opts.job, kind=kind, provider=provider.NAME,
	           model=observed.get("observed_model", model), effort=observed.get("observed_effort", effort),
	           seconds=seconds, exit=rc, follow_up=follow_up, session=observed.get("agent_id", session))
	if context_of.is_review(kind) and not follow_up:
		found = review_run.joint(brief.decode("utf-8-sig", errors="replace"))
		row["changes"] = len(found[1]) if found else 1
	ended = _record(opts.job, dict(worker_exit=exit_time, worker_rc=rc, worker_seconds=seconds, worker_tokens=tokens,
	                               pending_history=row), expected_run=run)
	if reviewing:
		_settle_review(opts, provider, ended, asked=asked, run=run, work=work, root=root, log=log, session=row["session"], tasks=tasks, project=key,
		               model=row["model"], limit=M.P.safe_int((assigned or {}).get("tokens"), 0), status=located(status))
	_publish(ended, opts.runs_log)
	_record(opts.job, dict(pending_history=None), expected_run=run)
	print(f"{args[0]} exit {rc}, {tokens if tokens is not None else 'unknown'} tokens, {M.PC.format_seconds(seconds)}")
	shown = final if _has_text(final) else report
	if shown.is_file() and not getattr(opts, "chain", False):	# a chain ends with one line per job
		print(shown.read_text(encoding="utf-8", errors="replace"), end="")
	return rc, ended


def _settle_review(opts, provider, entry, *, asked, run, work, root, log, session, tasks, project, model, limit, status):
	"""Judge an ended review (review_run.settle) and post what does not count; a failure here is told, never fatal."""
	try:
		brief = asked.decode("utf-8-sig", errors="replace")
		from smk.usage import context_tuning
		compactions = os.path.join(M.STATE, for_master(context_tuning, M._submod).COMPACTIONS_FILE)
		overrun = provider.review_overrun(str(root), session, str(log), compactions, limit)
		if entry.get("worker_rc") and overrun[0] not in ("limit", "compacted"):
			return	# a run that failed for another reason gave no review

		def queue(job, path):
			from smk.jobqueue import agent_job
			return agent_job.queue_repeat(job, path, tasks, provider.NAME, model, project, str(root))

		message = review_run.settle(job=opts.job, run=run, brief=brief, work=work, tasks=tasks, provider=provider.NAME, model=model,
		                            overrun=overrun, status_path=status, queue=queue)
	except Exception as ex:
		message = "review %s could not be checked (%s: %s): do not count it as a pass." % (opts.job, type(ex).__name__, ex)
	if message:
		from smk.session import inbox
		print(message)
		inbox.post(opts.job, message, quiet=True, project_id=project)


def _run_chain(opts):
	"""Drain messages after each child exits, keeping the exclusive job lock across resumes."""
	from smk.agents import agent_messages
	messages = for_master(agent_messages, M._submod)
	queued = []
	try:
		while True:
			opts.stop()
			with contextlib.ExitStack() as opts.beats:
				rc, ended = _run(opts, queued)
			reason = f"Provider exited with code {rc}." if rc else ""
			messages.finish_followups(queued, reason)
			queued = messages.followups(opts.job, ended["run_id"], ended.get("work_dir"))
			if not queued:
				return rc
			reason = messages.followup_refusal(rc, ended)
			if reason:
				messages.finish_followups(queued, reason)
				print(f"Automatic follow-up skipped. {reason}", file=sys.stderr)
				return rc
	except M.PC.WorkerStopUnconfirmed as exc:
		# Leave the worker identity for _recover. No terminal receipt or follow-up yet.
		_record(opts.job, dict(launcher_pid=None), expected_run=opts.claim)
		print(f"agent-run: {opts.job}: timeout, {exc}", file=sys.stderr)
		return 124
	except BaseException as exc:
		entry = messages._entry(opts.job) or {}
		if opts.claim and entry.get("run_id") == opts.claim and entry.get("launcher_pid") == os.getpid():
			run = entry["run_id"]
			if not entry.get("worker_exit"):
				seconds = round(time.monotonic() - opts.started, 3)
				entry = _interrupted(entry, getattr(exc, "code", 1), seconds)
				_publish(entry, opts.runs_log)
				_record(opts.job, dict(pending_history=None), expected_run=run)
			pending = messages.pending_followups(opts.job, run)
			if entry.get("followup_from"):
				pending.extend(messages.pending_followups(opts.job, entry["followup_from"]))
			pending.extend(row for row in queued if "mail" in row and row["mail"].exists())
			messages.finish_followups(pending, f"Foreground run interrupted: {exc}" if str(exc) else "Foreground run interrupted.")
		raise
	finally:
		entry = messages._entry(opts.job) or {}
		if opts.claim and entry.get("run_id") == opts.claim and entry.get("launcher_pid") == os.getpid() and entry.get("worker_exit"):
			entry = _record(opts.job, dict(launcher_pid=None), expected_run=entry["run_id"])
			path = M.status_abspath(entry)
			done = status_files.status_final(path, decorated=True)
			sweep = entry.get("job_kind") == "sweep" and not (path and os.path.exists(path))
			from smk.base import suspension
			if suspension.active() and not done:
				if path:
					with M.PC.protected_append(status_files.registered_status(path, entry)) as report:
						report.write(b"\nSTATUS: STOPPED by user\n")
				_record(opts.job, dict(final="STATUS: STOPPED by user", outcome="STOPPED"), expected_run=entry["run_id"])
			signals.emit("worker_exited", agent=opts.job, tasks=entry.get("tasks", []), run_id=entry["run_id"])
			if not entry.get("pending_history") and not entry.get("archived") and (done or (sweep and not entry.get("worker_rc"))):
				results.finish_agent(opts.job, "status file" if done else "agent-done", decorated=True, expected=entry,
				                     model=entry.get("observed_model") or entry.get("requested_model"),
				                     provider=entry["provider"], kind=entry["job_kind"], tokens=entry.get("worker_tokens"))


def _has_text(path):
	return path.is_file() and bool(path.read_bytes().strip())


def _settle_report(report, final):
	"""The closing message is the report unless the job wrote one itself."""
	if _has_text(final) and not _has_text(report):
		M.P.write_atomic(str(report), final.read_bytes())


def _job_name(parser, name):
	M.check_job_name(name)
	if name == "." or "/" in M.PC.posix_path(name) or ":" in name:
		parser.error("invalid job name")


@contextlib.contextmanager
def _job_lock(job):
	"""The exclusive run lock of JOB."""
	locks = Path(M.STATE) / "agent-run-locks"
	locks.mkdir(parents=True, exist_ok=True)
	with (locks / (job + ".lock")).open("a+b") as lock:
		if not M.lock_try(lock):
			raise ValueError(f"job {job} is still running")
		yield


def _check_run_id(opts):
	if opts.run_id and (_history_contains(opts.run_id) or any(
		e.get("run_id") == opts.run_id and not (e.get("agent") == opts.job and registry.unstarted_run(e)) for e in M.read_procs())):
		raise ValueError("run ID already used")


def _next_options(opts, step, tasks, provider):
	"""The options of the chain step (job, brief, kind): the first job's launch options, its own model, context and folders."""
	job, brief, kind = step
	new = argparse.Namespace(**vars(opts))
	new.job, new.brief, new.kind, new.task = job, Path(brief), kind, ",".join(map(str, tasks)) or None
	new.provider = opts.provider or provider
	new.model = new.effort = new.status = new.run_id = new.context_limit = new.model_reason = None
	new.length, new.follow_up, new.claim = None, False, None
	if opts.work_dir:
		first = str(opts.work_dir.expanduser().absolute())
		new.work_dir = Path(first).parent / job
		new.provider_arg = [a.replace(first, str(new.work_dir)) for a in opts.provider_arg]
	return new


def _check_step(opts, plan):
	"""Why this later job cannot start now, else None; raises like the start itself."""
	from smk.agents import agent_messages
	registered = for_master(agent_messages, M._submod)._entry(opts.job) or {}
	root = opts.root or M.PROJECT
	if M.PROJECTS and not opts.root:
		root = M.PROJECTS.folder(M.project_for_tasks(launch.tasks_for(opts.job, opts.task, registered, False), None))
	reason = chain.chain_blocked(plan, M.P.canonical_provider(opts.provider), opts.kind, str(root))
	if reason is not None:
		return reason
	with _job_lock(opts.job):
		_run(opts, dry=True)


def _start_step(opts, first_work):
	"""Run one later job of a chain the normal way; environment values that name the first work folder follow the job."""
	saved = {k: v for k, v in os.environ.items() if first_work and v == first_work and opts.work_dir}
	os.environ.update({k: str(opts.work_dir) for k in saved})
	try:
		with _job_lock(opts.job):
			_recover(opts.job)
			return _run_chain(opts)
	finally:
		os.environ.update(saved)


def _chain(opts, parser, plan):
	"""Run the first job, then the --then jobs while each ends well. -> (exit code, ended well, report lines)."""
	def first_entry():
		from smk.agents import agent_messages
		return for_master(agent_messages, M._submod)._entry(opts.job) or {}

	# Every later brief passes the start checks before the first job starts.
	entry = first_entry()
	tasks = launch.tasks_for(opts.job, opts.task, entry, opts.follow_up)
	provider = ((entry.get("agent_run") or {}).get("provider") if opts.follow_up else None) or opts.provider \
		or next((p.NAME for p in M.P.iter_providers() if p.AGENT_DEFAULT), None)
	for step in opts.then:
		_job_name(parser, step[0])
		reason = _check_step(_next_options(opts, step, tasks, provider), plan)
		if reason is not None:
			raise ValueError(f"--then {step[0]}: {reason}")
	with _job_lock(opts.job):
		_recover(opts.job)
		_check_run_id(opts)
		rc = _run_chain(opts)
	entry = first_entry()
	provider, tasks = entry.get("provider") or provider, entry.get("tasks") or tasks
	work = str(opts.work_dir.expanduser().absolute()) if opts.work_dir else entry.get("work_dir")

	def options(step):
		return _next_options(opts, step, tasks, provider)

	return chain.run_chain(plan, opts.job, rc, opts.then, lambda step: _check_step(options(step), plan),
	                          lambda step: _start_step(options(step), work))


def _names(value):
	"""Split a comma-separated option value into names."""
	names = [name.strip() for name in value.split(",")]
	if not all(names):
		raise argparse.ArgumentTypeError(f"empty name in {value!r}")
	return names


def main(argv):
	"""agent-run; in a detached copy a launch that fails late is posted to the inbox (smk.agents.detach)."""
	if not detach.take():
		return _main(argv)
	job = detach.job_name()
	try:
		rc = _main(argv)
	except SystemExit as exc:
		detach.failed_start(job, exc.code or 1)
		raise
	detach.failed_start(job, rc)
	return rc


def _main(argv):
	"""Parse agent-run arguments and report configuration and launch errors without a traceback."""
	parser = argparse.ArgumentParser(prog="master.py agent-run", allow_abbrev=False,
	                                 usage="%(prog)s JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR] [--task N] [--kind K] [--length short|long] [--limit MINUTES | --no-runtime-limit]\n"
	                                       "       [--context-limit N|research|max|max-window] [--context-reason TEXT] [--model-reason TEXT] [--startup-timeout SECONDS] [--run-id ID]\n"
	                                       "       [--with-tools TOOL[,TOOL]] [--with-mcp NAME[,NAME]] [--full]\n"
	                                       "       [--then JOB BRIEF_FILE KIND]... [--group NAME]\n"
	                                       "       %(prog)s --follow-up JOB TEXT_FILE [--limit MINUTES | --no-runtime-limit] [--context-limit N|research|max|max-window] [--context-reason TEXT]")
	parser.add_argument("job", metavar="JOB")
	parser.add_argument("brief", type=Path, metavar="BRIEF_FILE")
	parser.add_argument("--follow-up", action="store_true")
	parser.add_argument("--task")
	parser.add_argument("--kind")
	parser.add_argument("--length", choices=launch_modes.AGENT_LENGTHS, help="short or long job; default: by the kind, in doubt long")
	runtime = parser.add_mutually_exclusive_group()
	runtime.add_argument("--limit", type=float, help="minutes; default: the provider's (none for Claude and Codex, 180 for Gemini, else 60)")
	runtime.add_argument("--no-runtime-limit", action="store_true", help="no runtime limit, for providers without a default one")
	parser.add_argument("--startup-timeout", type=float, default=60, help="maximum seconds for a startup header")
	parser.add_argument("--run-id", help="fresh invocation ID supplied by a launch adapter")
	parser.add_argument("--work-dir", type=Path)
	parser.add_argument("--status", type=Path)
	parser.add_argument("--ground-rules")
	parser.add_argument("--rules", help="kinds or rule areas of this job (projects with `hard_rules_areas`); default: found in the brief and task")
	parser.add_argument("--workspace", action="store_true", help="require the Codex workspace sandbox")
	parser.add_argument("--runs-log", type=Path, help="also append each run to this JSONL file")
	parser.add_argument("--provider-arg", action="append", default=[], help="one additional provider argument")
	parser.add_argument("--provider", help="gpt (default), gemini, copilot, kimi or claude; claude runs `claude -p` on the account's own login")
	parser.add_argument("--model")
	parser.add_argument("--effort")
	parser.add_argument("--context-reason", metavar="TEXT", help="why a review gets less than the largest window")
	parser.add_argument("--context-limit", metavar="N|research|max|max-window", help="hard context limit of the job (top and deep models need one)")
	parser.add_argument("--model-reason", metavar="TEXT", help="why the job needs a top or deep model (required for them)")
	parser.add_argument("--root", type=Path)
	parser.add_argument("--with-tools", type=_names, default=[], metavar="TOOL[,TOOL]", help="Claude: built-in tools added to the lean start")
	parser.add_argument("--with-mcp", type=_names, default=[], metavar="NAME[,NAME]", help="Claude: MCP servers of the project's .mcp.json")
	parser.add_argument("--full", action="store_true", help="Claude: the CLI's normal start with skills, MCP servers and all tools")
	parser.add_argument("--then", nargs=3, action="append", default=[], metavar=("JOB", "BRIEF_FILE", "KIND"),
	                    help="start this job after the one before ended with STATUS: DONE (at most 3 times)")
	parser.add_argument("--group", metavar="NAME", help="wake the master once, when the last job of the group ends")
	parser.add_argument("--detach", action="store_true",
	                    help="start in an own session and return; master.py listen reports the end (hosts woken by a background call)")
	parser.add_argument("--check", action="store_true", help="only the checks before a start: exit 0, 2 refused, 4 no quota now")
	opts = parser.parse_args(argv)
	M.check_job_name(opts.job)
	if not math.isfinite(opts.startup_timeout) or opts.startup_timeout <= 0:
		parser.error("--startup-timeout requires positive seconds")
	if opts.run_id is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", opts.run_id):
		parser.error("invalid run ID")
	if opts.job == "." or "/" in M.PC.posix_path(opts.job) or ":" in opts.job:
		parser.error("invalid job name")
	if opts.follow_up and any(v is not None for v in (opts.model, opts.effort, opts.root, opts.task, opts.kind, opts.length)):
		parser.error("--follow-up uses the earlier run's provider, model, effort, length and working directory")
	if opts.follow_up and (opts.with_tools or opts.with_mcp or opts.full):
		parser.error("--follow-up keeps the start options of the earlier run")
	if opts.full and (opts.with_tools or opts.with_mcp):
		parser.error("--full already includes every tool and MCP server")
	if opts.detach:
		return detach.start(os.path.join(home.KIT_DIR, "master.py"), ["agent-run"] + [a for a in argv if a != "--detach"], opts.job)
	offered = os.environ.pop("SMK_QUEUE_RUN_ID", None)	# a queue job's run id; popped: the agent and what it starts get none
	if not opts.run_id and offered and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", offered):
		opts.run_id = offered
	joined = finished = False
	try:
		plan = chain.chain_plan(opts.job, opts.then, opts.group)
		opts.claim = None
		if opts.check:
			_run(opts, dry=True)
			return 0
		opts.chain = bool(opts.then)
		opts.wake = " ".join((["chain " + " > ".join([opts.job] + [s[0] for s in opts.then])] if opts.then else [])
		                     + (["group " + opts.group] if opts.group else [])) or None
		since = batching.newest() if opts.group else 0
		if opts.group:
			batching.group_join(opts.group, opts.job)
			joined = True
		from smk.base import suspension
		with M.PC.stop_requests() as requested:
			def stop():
				if suspension.active():
					raise M.PC.StopRequested(2)
				requested()
			opts.stop = stop
			if plan:
				rc, ok, lines = _chain(opts, parser, plan)
			else:
				with _job_lock(opts.job):
					_recover(opts.job)
					_check_run_id(opts)
					rc = _run_chain(opts)
			signalled = None
			if plan or opts.group:	# a signal during the last job or the reading of its result has not been seen yet
				try:
					opts.stop()
				except M.PC.StopRequested as exc:
					signalled = exc
		finished = True
	except M.PC.StopRequested as exc:
		print(f"agent-run: {exc}", file=sys.stderr)
		return exc.code
	except launch.QuotaRefused as exc:
		print(f"agent-run: {exc}", file=sys.stderr)
		return 4
	except (OSError, ValueError) as exc:
		parser.error(str(exc))
	finally:
		if joined and not finished:	# the others of the group must not wait for this one
			batching.hold_end(opts.job, 1, opts.group, [f"{opts.job}: launch failed or stopped"])
	# Outside the job lock and the stop handlers: a follow-up can start and a signal ends the wait at once.
	if signalled:
		rc, ok = signalled.code, False
	if plan:
		print("chain:\n" + "\n".join("  " + line for line in lines))
		batching.hold_end(opts.job, rc, opts.group, lines, not ok)
	elif opts.group:
		ok, line = chain.job_result(opts.job, rc, since)
		batching.hold_end(opts.job, rc, opts.group, [line], not ok)
	else:
		batching.hold_end(opts.job, rc)
	return rc
