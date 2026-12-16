"""Foreground agent jobs, loaded by master.py with the kit module bound as M."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time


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


def _record(job, fields, reopen=False):
	"""Update the existing agent row under the registry lock and reopen its status on follow-up."""
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		rows = M.read_procs()
		entry = next((e for e in reversed(rows) if e.get("kind") == "agent" and e.get("agent") == job), None)
		if entry is None:
			raise ValueError(f"agent record for {job} disappeared during the run")
		if reopen:
			path = Path(M.status_abspath(entry.get("status")) or Path(fields["work_dir"]) / "status.md")
			path.parent.mkdir(parents=True, exist_ok=True)
			with path.open("a+b") as status:
				newline = b"\n"
				if status.seek(0, os.SEEK_END):
					status.seek(max(0, status.tell() - 8192))
					if b"\r\n" in status.read():
						newline = b"\r\n"
				status.write(newline + (time.strftime("%Y-%m-%d %H:%M:%S") + " Follow-up started.").encode() + newline)
			entry["status"] = str(path)
			for key in list(entry):
				if key.startswith("done") or key in ("ended", "final", "orphaned", "archived", "finished", "finished_tokens",
				                                      "announced", "reported", "reporting"):
					del entry[key]
			pid = M.session_pid()
			entry.update(added=time.strftime("%Y-%m-%d %H:%M:%S"), run_id=os.urandom(12).hex(),
			             pid=pid, lstart=M.proc_start_time(pid))
		entry.update(fields)
		M.write_procs(rows)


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


def _run(opts):
	"""Run a fresh or resumed job under its exclusive launch lock."""
	entry = next((e for e in reversed(M.read_procs()) if e.get("kind") == "agent" and e.get("agent") == opts.job), {})
	previous = entry.get("agent_run") if opts.follow_up else None
	session = None
	if opts.follow_up:
		if not previous:
			raise ValueError(f"no earlier run of {opts.job}")
		session = entry.get("agent_id")
		if not session:
			raise ValueError(f"the earlier run of {opts.job} has no session id")
	name = previous["provider"] if previous else opts.provider or "gpt"
	provider = M.P.get_provider(M.P.canonical_provider(name))
	if not provider:
		raise ValueError(f"unknown provider: {name}")
	root = Path(previous["root"]) if previous else (opts.root or Path(M.PROJECT)).expanduser().absolute()
	if not root.is_dir():
		raise ValueError(f"no working directory: {root}")
	brief = opts.brief.expanduser().read_bytes()
	cache = Path(M._work_root() or Path(M.STATE) / "agents")
	work = Path(previous["work"]) if previous else Path(entry.get("work_dir") or cache / opts.job).expanduser().absolute()
	index = Path(previous["index"]) if previous else Path(M.P.env_rag_dir() or Path(M.STATE) / "rag").expanduser().absolute()
	prompt, report = work / "prompt.md", work / "report.md"
	if previous:
		model, effort = entry.get("observed_model") or entry.get("requested_model"), entry.get("observed_effort")
	else:
		model, effort = _launch_selection(opts, provider, brief, entry)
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
	if opts.brief.expanduser().resolve() in outputs:
		raise ValueError("brief file conflicts with a job output")
	rules = b"" if opts.follow_up else _ground_rules(outputs)
	work.mkdir(parents=True, exist_ok=True)
	index.mkdir(parents=True, exist_ok=True)
	env = _environment(root, work, index)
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
	_record(opts.job, dict(agent_run=launch, provider=provider.NAME, work_dir=str(work), log=str(log),
	                      agent_id=session, requested_model=model, observed_model=model if previous else None,
	                      worker_pid=None, worker_lstart=None, worker_exit=None,
	                      observed_effort=effort, launch_effort=effort, **({"job_kind": kind} if kind else {})), reopen=opts.follow_up)
	M.PC.lower_priority()
	started = time.monotonic()
	with prompt.open("rb") as src, log.open("wb") as out, log.open("rb") as tail:
		with subprocess.Popen([os.path.abspath(executable), *args[1:]], cwd=root, env=env, stdin=src,
		                      stdout=out, stderr=subprocess.STDOUT) as proc:
			try:
				_record(opts.job, dict(worker_pid=proc.pid, worker_lstart=M.proc_start_time(proc.pid)))
				observed = provider._agent_startup(_startup_lines(tail, proc))
				if observed:
					if not model and observed.get("observed_model"):
						observed["requested_model"] = observed["observed_model"]
					_record(opts.job, observed)
				rc = proc.wait()
			except BaseException:
				if proc.poll() is None:
					proc.kill()
				raise
	_record(opts.job, dict(worker_exit=time.time()))
	seconds = round(time.monotonic() - started, 3)
	stats = _run_stats(provider, log)
	tokens = stats["tokens"]
	row = dict(stats, job=opts.job, kind=kind, provider=provider.NAME,
	           model=observed.get("observed_model", model), effort=observed.get("observed_effort", effort),
	           seconds=seconds, exit=rc, follow_up=opts.follow_up, session=observed.get("agent_id", session))
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		M.PC.state_files().append_jsonl(Path(M.STATE) / "agent-runs.jsonl", [row])
	print(f"{args[0]} exit {rc}, {tokens if tokens is not None else 'unknown'} tokens")
	if report.is_file():
		print(report.read_text(encoding="utf-8", errors="replace"), end="")
	return rc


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
			return _run(opts)
	except (OSError, ValueError) as exc:
		parser.error(str(exc))
