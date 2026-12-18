"""Foreground agent jobs, loaded by master.py with the kit module bound as M."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time
from smk.base import timefmt


def _ground_rules(outputs):
	"""Read the configured rules and leave a blank line before the brief."""
	default = Path(M.KIT_DIR) / "templates" / "agent-ground-rules.md"
	setting = M.CONFIG.get("agent_ground_rules", str(default))
	if setting is False:
		return b""
	if not isinstance(setting, str) or not setting.strip():
		raise ValueError("agent_ground_rules must be false or a file path")
	path = Path(M.PROJECT) / os.path.expanduser(setting)
	if path.resolve() in outputs:
		raise ValueError("agent_ground_rules file conflicts with a job output")
	rules = path.read_bytes()
	newline = b"\r\n" if b"\r\n" in rules else b"\n"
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
	env["SESSION_MASTER_RAG_DIR"] = str(index)
	env["PATH"] = str(guard) + os.pathsep + env.get("PATH", "")
	return env


def _record(job, fields, reopen=False, new_run=False, expected_run=None):
	"""Update the same run under the registry lock and reopen its status for a successor."""
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		rows = M.read_procs()
		entry = next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("agent") == job), None)
		if entry is None or (expected_run and entry.get("run_id") != expected_run):
			raise ValueError(f"agent record for {job} changed during the run")
		if reopen:
			path = Path(M.status_abspath(entry.get("status")) or Path(fields["work_dir"]) / "status.md")
			path.parent.mkdir(parents=True, exist_ok=True)
			M._append_agent_restart(path)
			entry["status"] = str(path)
			for key in list(entry):
				if key.startswith("done") or key in ("ended", "final", "orphaned", "archived", "finished", "finished_tokens",
				                                      "announced", "reported", "reporting"):
					del entry[key]
		if new_run:
			pid = M.session_pid()
			entry.update(added=timefmt.format_local(), run_id=os.urandom(12).hex(),
			             pid=pid, lstart=M.proc_start_time(pid))
		entry.update(fields)
		M.write_procs(rows)
		return entry


def _startup_lines(log, proc):
	"""Yield complete startup lines as Codex writes them to its combined log."""
	while True:
		running = proc.poll() is None
		start = log.tell()
		line = log.readline()
		if line.endswith(b"\n") or (line and not running):
			yield line.decode("utf-8", "replace")
		elif not running:
			return
		else:
			log.seek(start)
			time.sleep(0.05)


def _run_stats(provider, log):
	"""Count commands and searches in this invocation's log using the index usage classifier."""
	count_call = M._submod("index_use").count_call
	counts = dict(cli=0, mcp=0, greps=0, whole_reads=0)
	commands = 0
	with log.open(encoding="utf-8", errors="replace") as lines:
		tokens = provider.agent_tokens(lines)
		lines.seek(0)
		for tool, args in provider._agent_calls(lines):
			commands += tool == "Bash"
			count_call(counts, tool, args)
	return dict(tokens=tokens, commands=commands, index_searches=counts["cli"] + counts["mcp"], greps=counts["greps"])


def _launch_selection(opts, provider, brief, registered):
	"""Resolve explicit launch options, a matching brief, and applicable tier defaults in that order."""
	pid = provider.NAME
	settings = M.P.saved_settings(M.STATE, M.CONFIG)
	brief_model, brief_effort = None, None
	if registered.get("brief_model") and registered.get("provider") in (None, pid):
		brief_model, brief_effort = registered["brief_model"], registered.get("brief_effort")
	# A prior run may have recorded only the model. An empty effort still means explicit Auto.
	if brief_effort is None:
		text = brief.decode("utf-8-sig", errors="replace")
		line = M.BRIEF_MODEL_LINE.search(text)
		if line:
			model = line[1].split()[0]
			if M.P.infer_provider_from_model(model) in (None, pid):
				hint = M.BRIEF_EFFORT_LINE.match(text, line.end() + 1)
				brief_model, brief_effort = model, hint[1] if hint else ""
	requested = opts.model or "mid"
	model = brief_model if brief_model and not opts.model else M.P.resolve_model_tier(requested, pid, M.CONFIG, settings)
	if opts.effort is not None or model == brief_model:
		effort = M.P.validate_effort(pid, model, opts.effort if opts.effort is not None else brief_effort)
	else:
		effort = M.P.model_tier_efforts(M.CONFIG, settings).get(pid, {}).get(requested.strip().lower(), "")
	return (model if opts.model or brief_model or effort else None), effort


def _run(opts, queued=()):
	"""Run one invocation using the original session and launch options for any follow-up."""
	messages = M._submod("agent_messages")
	entry = messages._entry(opts.job) or {}
	follow_up = opts.follow_up or bool(queued)
	source_run = queued[0]["run_id"] if queued else None
	if source_run and (source_run != entry.get("run_id") or entry.get("launcher_pid") != os.getpid() or entry.get("archived")):
		raise ValueError(f"agent record for {opts.job} changed before the follow-up")
	previous = entry.get("agent_run") if follow_up else None
	session = None
	if follow_up:
		if not previous:
			raise ValueError(f"no earlier run of {opts.job}")
		session = entry.get("agent_id")
		if not session:
			raise ValueError(f"the earlier run of {opts.job} has no session id")
	name = previous["provider"] if previous else opts.provider or "gpt"
	provider = M.P.get_provider(M.P.canonical_provider(name))
	if not provider:
		raise ValueError(f"unknown provider: {name}")
	key = entry.get("project_id") or (M.project_for_tasks(M.infer_tasks(opts.job)[0]) if M.PROJECTS else "home")
	if M.PROJECTS and M.PROJECTS.selected and key != M.PROJECTS.selected:
		raise ValueError("project conflicts with registered job")
	target = M.PROJECTS.folder(key) if M.PROJECTS else M.PROJECT
	root = Path(previous["root"]) if previous else (opts.root or Path(target)).expanduser().absolute()
	if M.PROJECTS and (M.PROJECTS.of(str(root)) or "home") != key:
		raise ValueError("working directory conflicts with registered project")
	if not root.is_dir():
		raise ValueError(f"no working directory: {root}")
	brief = ("\n\n".join(row["text"] for row in queued).encode("utf-8") if queued else
	         opts.brief.expanduser().read_bytes())
	cache = Path(M._work_root() or Path(M.STATE) / "agents")
	work = Path(previous["work"]) if previous else Path(entry.get("work_dir") or cache / opts.job).expanduser().absolute()
	index = Path(previous["index"]) if previous else Path(M.P.env_rag_dir() or Path(M.STATE) / "rag").expanduser().absolute()
	if M.PROJECTS:
		index = Path(M.PROJECTS.index(key))
		if M.PROJECTS.of(str(work)) not in (None, "home"):
			raise ValueError("work folder inside added project")
		if key != "home":
			header = M.PROJECTS.instructions(key).encode()
			if not brief.startswith(header):
				brief = header + brief
	prompt, report = work / "prompt.md", work / "report.md"
	if previous:
		model, effort = entry.get("observed_model") or entry.get("requested_model"), entry.get("observed_effort")
	else:
		model, effort = _launch_selection(opts, provider, brief, entry)
		brief_text = brief.decode("utf-8-sig", errors="replace")
		launch_text, limit = M._brief_run_context(brief_text, provider.NAME, model, entry.get("context_limit"))
		if launch_text != brief_text:
			brief = launch_text.encode("utf-8")
	config = {"agent_sandbox": {provider.NAME: previous["sandbox"]}} if previous else M.CONFIG
	args = provider.agent_command(config, str(root), str(work), str(index), str(report), model, None if previous else effort)
	sandbox = "off" if args[args.index("--sandbox") + 1] == "danger-full-access" else "workspace"
	if session:
		args = provider._agent_resume(args, session, effort)
	executable = M.PC.find_program(args[0])
	if not executable:
		raise ValueError(f"{args[0]} not found on PATH")
	log = work / (args[0] + ".log")
	outputs = {p.resolve() for p in (prompt, report, log)}
	if previous:
		outputs.add(Path(M.status_abspath(entry.get("status")) or work / "status.md").resolve())
	if not queued and opts.brief.expanduser().resolve() in outputs:
		raise ValueError("brief file conflicts with a job output")
	rules = b"" if follow_up else _ground_rules(outputs)
	work.mkdir(parents=True, exist_ok=True)
	index.mkdir(parents=True, exist_ok=True)
	try:	# keep the earlier run's selected files before the report and log are cleared; never blocks the launch
		M._submod("job_results").keep_run(opts.job, work)
	except (OSError, ValueError) as exc:
		print(f"results: earlier run not kept: {exc}", file=sys.stderr)
	env = _environment(root, work, index)
	if M.PROJECTS:
		env["SESSION_MASTER_PROJECT_ID"] = key
		env["SESSION_MASTER_RAG_DIR"] = M.PROJECTS.rag
	M.P.write_atomic(str(prompt), rules + brief)
	M.P.write_atomic(str(report), b"")
	M.P.write_atomic(str(log), b"")
	brief_text = "" if previous else brief.decode("utf-8-sig", errors="replace")
	kind = entry.get("job_kind")
	if not kind:
		_, _, kind = M._submod("agent_metadata").Sources().resolve(
			dict(agent=opts.job, provider=provider.NAME, model=model), entry, prompt=brief_text, use_transcript=False)
	if not entry:
		M.agent_add(M.session_owner_name(M.session_pid()), opts.job, f"foreground agent {opts.job}", None,
		            quiet=True, work_dir=str(work), provider=provider.NAME, model=model, job_kind=kind, prompt=brief_text)
	launch = dict(provider=provider.NAME, root=str(root), work=str(work), index=str(index), sandbox=sandbox)
	context = {"context_limit": limit} if not follow_up and (limit or entry.get("context_limit")) else {}
	run = _record(opts.job, dict(agent_run=launch, provider=provider.NAME, work_dir=str(work), log=str(log),
	                            agent_id=session, requested_model=model, observed_model=model if previous else None,
	                            launcher_pid=os.getpid(), launcher_lstart=M.proc_start_time(os.getpid()),
	                            worker_pid=None, worker_lstart=None, worker_exit=None, followup_from=source_run,
	                            observed_effort=effort, launch_effort=effort, **context, **({"job_kind": kind} if kind else {})),
	              reopen=follow_up or bool(entry.get("agent_run")), new_run=True,
	              expected_run=entry.get("run_id"))["run_id"]
	M.PC.lower_priority()
	started = time.monotonic()
	with prompt.open("rb") as src, log.open("wb") as out, log.open("rb") as tail:
		with subprocess.Popen([os.path.abspath(executable), *args[1:]], cwd=root, env=env, stdin=src,
		                      stdout=out, stderr=subprocess.STDOUT) as proc:
			try:
				_record(opts.job, dict(worker_pid=proc.pid, worker_lstart=M.proc_start_time(proc.pid)), expected_run=run)
				observed = provider._agent_startup(_startup_lines(tail, proc))
				if observed:
					if session and observed.get("agent_id", session) != session:
						raise ValueError("provider reported a different session on resume")
					if not model and observed.get("observed_model"):
						observed["requested_model"] = observed["observed_model"]
					_record(opts.job, observed, expected_run=run)
				rc = proc.wait()
			except BaseException:
				if proc.poll() is None:
					proc.kill()
				raise
	ended = _record(opts.job, dict(worker_exit=time.time()), expected_run=run)
	seconds = round(time.monotonic() - started, 3)
	stats = _run_stats(provider, log)
	tokens = stats["tokens"]
	row = dict(stats, project_id=key, job=opts.job, kind=kind, provider=provider.NAME,
	           model=observed.get("observed_model", model), effort=observed.get("observed_effort", effort),
	           seconds=seconds, exit=rc, follow_up=follow_up, session=observed.get("agent_id", session))
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		M.PC.state_files().append_jsonl(Path(M.STATE) / "agent-runs.jsonl", [row])
	print(f"{args[0]} exit {rc}, {tokens if tokens is not None else 'unknown'} tokens")
	if report.is_file():
		print(report.read_text(encoding="utf-8", errors="replace"), end="")
	return rc, ended


def _run_chain(opts):
	"""Drain messages after each child exits, keeping the exclusive job lock across resumes."""
	messages = M._submod("agent_messages")
	queued = []
	try:
		while True:
			rc, ended = _run(opts, queued)
			reason = f"Provider exited with code {rc}." if rc else ""
			messages.finish_followups(queued, reason)
			queued = messages.pending_followups(opts.job, ended["run_id"])
			if not queued:
				return rc
			if not reason and not ended.get("agent_id"):
				reason = "The run did not report a resumable session ID."
			status = M.status_last(ended.get("status")).upper().split()
			if not reason and (ended.get("archived") or status[:2] in (["STATUS:", "STOPPED"], ["STATUS:", "CANCELLED"])):
				reason = "The agent was stopped or archived."
			if reason:
				messages.finish_followups(queued, reason)
				print(f"Automatic follow-up skipped. {reason}", file=sys.stderr)
				return rc
	except (OSError, ValueError, KeyboardInterrupt) as exc:
		entry = messages._entry(opts.job) or {}
		if entry.get("launcher_pid") == os.getpid():
			run = entry["run_id"]
			_record(opts.job, dict(worker_exit=time.time()), expected_run=run)
			pending = messages.pending_followups(opts.job, run)
			if entry.get("followup_from"):
				pending.extend(messages.pending_followups(opts.job, entry["followup_from"]))
			messages.finish_followups(pending, f"Foreground run interrupted: {exc}" if str(exc) else "Foreground run interrupted.")
		raise
	finally:
		entry = messages._entry(opts.job) or {}
		if entry.get("launcher_pid") == os.getpid():
			_record(opts.job, dict(launcher_pid=None), expected_run=entry["run_id"])


def main(argv):
	"""Parse agent-run arguments and report configuration and launch errors without a traceback."""
	parser = argparse.ArgumentParser(prog="master.py agent-run", allow_abbrev=False,
	                                 usage="%(prog)s JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR]\n"
	                                       "       %(prog)s --follow-up JOB TEXT_FILE")
	parser.add_argument("job", metavar="JOB")
	parser.add_argument("brief", type=Path, metavar="BRIEF_FILE")
	parser.add_argument("--follow-up", action="store_true")
	parser.add_argument("--provider")
	parser.add_argument("--model")
	parser.add_argument("--effort")
	parser.add_argument("--root", type=Path)
	opts = parser.parse_args(argv)
	M.check_job_name(opts.job)
	if opts.job == "." or "/" in M.PC.posix_path(opts.job) or ":" in opts.job:
		parser.error("invalid job name")
	if opts.follow_up and any(v is not None for v in (opts.provider, opts.model, opts.effort, opts.root)):
		parser.error("--follow-up uses the earlier run's provider, model, effort and working directory")
	try:
		locks = Path(M.STATE) / "agent-run-locks"
		locks.mkdir(parents=True, exist_ok=True)
		with (locks / (opts.job + ".lock")).open("a+b") as lock:
			if not M.lock_try(lock):
				raise ValueError(f"job {opts.job} is still running")
			return _run_chain(opts)
	except (OSError, ValueError) as exc:
		parser.error(str(exc))
