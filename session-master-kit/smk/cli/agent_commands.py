"""Handlers of the commands about agents and processes: registry, briefs, results, closing, archive, copies."""
import os
import sys
import time

from smk.agents import briefs
from smk.agents import closing
from smk.agents import hints
from smk.agents import overview
from smk.agents import registry
from smk.session import running
from smk.agents import results
from smk.agents import status_files
from smk.agents import workdirs
from smk.agents import workflows
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
from smk.cli import status
from smk.cli import checks
from smk.cli import options
from smk.cli import table
from smk.session import home
from smk.session import master_lock
from smk.session import processes


def cmd_proc_add(name, a):
	"""proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]: register a long-running process."""
	if len(a) < 4 or a[0] != "--from":
		return table.NO_MATCH
	opts = {}
	rest = a[4:]
	while len(rest) >= 2 and rest[0] in ("--log", "--status"):
		opts[rest[0][2:]] = rest[1]
		rest = rest[2:]
	registry.proc_add(a[1], int(a[2]), a[3], **opts)


def cmd_agent_add(name, a):
	"""agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]] [--device NAME] [--est D] [--work-dir DIR | --no-work-dir] [--context-limit N|research|max]:
	register a sub-agent. Top and deep models (--model) need --context-limit unless an earlier entry of the agent has one."""
	a, wd_opts = checks._agent_add_split(a)
	limit = wd_opts.pop("context_limit", None)
	if limit is not None:
		ctx = _submod("agent_context")
		tokens, reason = ctx._parse(ctx.manual_limit(limit), wd_opts.get("provider") or "claude", wd_opts.get("model"))
		wd_opts["context_limit"] = {"tokens": tokens, "reason": reason}
	if not (len(a) in (6, 8) and a[0] == "--from" and a[4] == "--status" and (len(a) == 6 or a[6] == "--task")):
		return table.NO_MATCH
	workdirs.check_job_name(a[2])
	status = status_files.clean_status_path(a[5])
	root = _submod("copies").copy_path(a[2]) or os.environ.get("AGENT_ROOT")
	tasks = _submod("ledger").parse_tasks(a[7]) if len(a) == 8 else None	# 10.2.0
	prior = next((e for e in reversed(running.read_procs()) if e.get("kind") == "agent" and e.get("agent") == a[2]), {})
	prior = dict(prior, tasks=tasks) if tasks and prior else prior
	key = registry.job_project(tasks or prior.get("tasks") or registry.infer_tasks(a[2], a[3])[0], prior, status)
	if not status_files.copy_status_path(a[2], root, status, key) and not status_files.registered_copy_status(status):
		status = registry.job_status(status, a[2], key, prior)
	overview.load_warnings(skip_agent=a[2])
	wdir = workdirs.make_work_dir(a[2], wd_opts.pop("work_dir"), wd_opts.pop("no_work_dir"))
	unknown = registry.unknown_tasks(tasks)
	registry.agent_add(a[1], a[2], a[3], status, tasks=tasks, work_dir=wdir, require_limit=True, **wd_opts)
	if unknown:
		print("WARNING: no such task %s: registered all the same; add it before agent-done, or the link is dropped" % ", ".join("T%d" % n for n in unknown), file=sys.stderr)
	if wdir:
		print(f"work dir: {wdir}")


def cmd_agent_device(name, a):
	"""agent-device JOB NAME|--clear: add a device or clear the job's manual tags."""
	if len(a) != 2:
		return table.NO_MATCH
	registry.agent_device(a[0], None if a[1] == "--clear" else checks.device_name(a[1]))


def cmd_agent_run(name, a):
	"""agent-run JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR]: start an agent from a brief."""
	sys.exit(_submod("agent_run").main(a))


def cmd_agent_message(name, a):
	"""agent-message send JOB "TEXT" | list [JOB] | forward N | forwarded N | failed N "REASON"."""
	return _submod("agent_messages").cli(a)


def cmd_index_use(name, a):
	"""index-use [JOB] [--json]: search and whole-file read counts from agent transcripts."""
	_submod("index_use").cli(a)


def cmd_agent_done(name, a):
	"""agent-done AGENT [options]: an agent finished (token ledger line, tokens of the linked tasks)."""
	if not a:
		return table.NO_MATCH
	opts = {}
	rest = a[1:]
	while rest:
		if rest[0] == "--force":
			opts["force"] = True
			rest = rest[1:]
			continue
		if len(rest) < 2 or rest[0] not in ("--run-id", "--tokens", "--model", "--kind", "--task", "--seconds", "--duration-ms", "--files", "--plus", "--minus", "--assets", "--result", "--rework", "--note"):
			break
		opts[rest[0][2:].replace("-", "_")] = rest[1]
		rest = rest[2:]
	if rest:
		sys.stderr.write("agent-done: unknown or incomplete option %s; nothing was changed\n" % " ".join(rest))
		sys.exit(2)
	results.agent_done(a[0], **opts)


def cmd_models(name, a):
	"""models [--kind K] [--json]: agent results by provider, model and kind."""
	kind = options._opt(a, "--kind")
	if a not in ([], ["--json"]):
		sys.exit("usage: master.py models [--kind K] [--json]")
	_submod("model_feedback").show(kind, bool(a))


def cmd_tokens_report(name, a):
	"""tokens [--days D]: the token ledger."""
	_submod("reporting").tokens_report(a[a.index("--days") + 1] if "--days" in a else None, project_id=home.PROJECTS.selected if home.PROJECTS else None)


def cmd_procs(name, a):
	"""procs [--all]: registered processes and agents."""
	overview.procs_list("--all" in a)


def cmd_proc_wait(name, a):
	"""proc-wait [PID ...]: block until one (default: any registered live) process ends.
	With --file / --match / --timeout: one wait that fits a foreground command (see one_wait)."""
	if any(x.startswith("--") for x in a):
		sys.exit(one_wait(*checks._one_wait_args(a)))
	overview.proc_wait([int(x) for x in a])


def one_wait(pids, path, pattern, limit, every=1.0):
	"""Block until one of PIDS ends, a line of the file PATH matches PATTERN, or LIMIT seconds pass; print one line.
	-> 0 ended or matched, 3 time limit. Reads only: the registry is not touched. The file may appear later or be rewritten."""
	started = time.monotonic()
	offset, identity = 0, None
	while True:
		# The process first, the file second: a last line written just before the end is still seen.
		ended = next((p for p in pids if PC.pid_alive(p) is False or PC.pid_zombie(p)), None)
		if path:
			try:
				with open(path, "rb") as f:
					st = os.fstat(f.fileno())
					if (st.st_dev, st.st_ino) != identity or st.st_size < offset:
						offset, identity = 0, (st.st_dev, st.st_ino)
					f.seek(offset)
					for raw in f:
						line = raw.decode("utf-8", "replace").rstrip("\r\n")
						if pattern.search(line):
							print("WAIT: match in %s: %s" % (path, line[:300]))
							return 0
						if raw.endswith(b"\n"):
							offset += len(raw)	# an unfinished line is read again
			except OSError:
				pass
		waited = time.monotonic() - started
		if ended is not None:
			print("WAIT: pid %d ended after %d s" % (ended, waited))
			return 0
		if waited >= limit:
			print("WAIT: time limit of %g s reached, nothing happened yet" % limit)
			return 3
		time.sleep(min(every, limit - waited))


def cmd_close_status(name, args):
	"""close-status --list | --auto [--dry] | --all "REASON" [--min-hours H] [--dry] | JOB "REASON": close status files."""
	if args == ["--list"]:	# 9.6.0: every status file without a STATUS line whose work looks over
		if not closing.close_lines(show=10 ** 6):
			print("no status file to close")
	elif args[:1] == ["--auto"]:	# T80
		closing.close_auto("--dry" in args)
	elif args[:1] == ["--all"]:	# 9.7.0: close every --list row quiet for >= --min-hours (default 24)
		rest = [x for x in args[1:]]
		mh = 24.0
		if "--min-hours" in rest:
			i = rest.index("--min-hours")
			mh = float(rest[i + 1])
			del rest[i:i + 2]
		dry = "--dry" in rest
		rest = [x for x in rest if x != "--dry"]
		if not rest or rest[0].startswith("-"):
			sys.exit('usage: master.py close-status --all "REASON" [--min-hours H] [--dry]')
		closing.close_all(" ".join(rest), mh, dry)
	elif len(args) >= 2 and not args[0].startswith("-"):	# 9.6.0: append a dated line + STATUS: DONE
		closing.close_status(args[0], " ".join(args[1:]))
	else:
		return table.NO_MATCH


def cmd_code_agents(name, args):
	"""code-agents [FILE ...]: RUNNING agents whose status or brief names FILE (or any source file)."""
	for a, k, n in hints.code_agents(args):
		print("%s %s %s" % (a, k, ", ".join(n)))


def status_all(full=False):
	"""Print the live master's model warning and the agent status overview."""
	lock = master_lock.read_lock()
	if processes.owner_state(lock) == "alive":
		_submod("maintenance").master_model_warning_line(lock)
	overview.status_all(full=full)


def cmd_workflow(name, args):
	"""workflow [RUN N]: list the workflow runs of the master's session, or name the task of one (master only)."""
	if not args:
		print("\n".join(workflows.lines(show_all=True)) or "no workflow runs")
		return
	tasks = _submod("ledger").parse_tasks(args[1]) if len(args) == 2 else ()
	if len(tasks) != 1 or registry.unknown_tasks(tasks):
		sys.exit("usage: master.py workflow [RUN N]  (N: an existing task)")
	if args[0] not in [r["run"] for r in workflows.scan(usage=False)]:
		sys.exit("workflow: no run %s of the master's session" % args[0])
	owner = master_lock.master_blocks(processes.session_pid())
	if owner:
		sys.exit("workflow: only the master session names the task of a run (%s)" % owner)
	workflows.assign(args[0], tasks[0])
	print("%s -> T%d" % (args[0], tasks[0]))


def cmd_status_all(name, args):
	"""status-all [--full]: agents that need attention, blocked tasks, unhandled answers, counts of reports."""
	if args not in ([], ["--full"]):
		sys.exit("usage: master.py status-all [--full]")
	status_all(full=bool(args))
	status.print_chats()


def cmd_archive(name, args):
	"""archive AGENT... | archive --orphaned-before YYYY-MM-DD [--keep-dir] [--force]: hide old or orphaned agents."""
	if not args:
		return table.NO_MATCH
	keep_dir = "--keep-dir" in args
	force = "--force" in args
	args = [x for x in args if x not in ("--keep-dir", "--force")]
	before = options._opt(args, "--orphaned-before")
	overview.archive(tuple(args), before, keep_dir=keep_dir, force=force)


def cmd_archive_state(name, args):
	"""archive-state [--older-than DAYS] [--dry-run] [--only PARTS]: move old closed records into archive/."""
	_submod("archiver").cli(args)


def cmd_sweep_work(name, args):
	"""sweep-work [--dry-run] [--grace-hours H]: remove work folders and copies of finished agents."""
	sys.exit(_submod("work_sweep").cli(args))


def cmd_results(name, args):
	"""results [JOB] [--run N]: saved job results and dated runs."""
	sys.exit(_submod("job_results").cli(args))


def cmd_wait_load(name, args):
	"""Wait for the one-minute load to fall below a positive limit."""
	import math
	import time
	from smk.base import platform_compat as PC
	from smk.base.errors import KitError
	from smk.session import observations
	try:
		limit = float(args[0]) if len(args) == 1 else 0
	except ValueError:
		limit = 0
	if not math.isfinite(limit) or limit <= 0:
		raise KitError("usage: master.py wait-load LIMIT")
	load = PC.load_average()
	if load is not None and load < limit:
		return
	with observations.waiting("load below %g" % limit, retry=5):
		while load is not None and load >= limit:
			time.sleep(5)
			load = PC.load_average()
	if load is None:
		raise KitError("load average unavailable")


def cmd_machine_runs(name, args):
	"""heavy ... | machine [--json]: heavy runs and the live masters of all projects on this machine."""
	sys.exit(_submod("machine_runs").cli(name, args))


def cmd_queue(name, args):
	"""queue ...: the job queue of the machines."""
	from smk.jobqueue import cli
	sys.exit(cli.cli(args))


def cmd_copies(name, args):
	"""copy | copies | copy-refresh | merge-copies: per-agent clones and their three-way merge."""
	sys.exit(_submod("copies").cli(name, args))


def cmd_copy_prewarm(name, args):
	"""copy-prewarm JOB... [--source DIR]: prepare the copies that brief --copy will reuse."""
	source = options._opt(args, "--source")
	if not args or any(a.startswith("-") for a in args):
		return table.NO_MATCH
	briefs.copy_prewarm(args, source)


def cmd_brief(name, args):
	"""brief JOB [options] | brief JOB --continue [options]: write the brief skeleton of a job and register it."""
	if not args or args[0].startswith("-"):
		return table.NO_MATCH
	retry = list(args)
	if home.PROJECTS and home.PROJECTS.selected:
		retry.extend(("--project", home.PROJECTS.selected))
	job = args.pop(0)
	reg = "--no-register" not in args
	args = [x for x in args if x != "--no-register"]
	task = options._opt(args, "--task")	# 10.2.0
	model = options._opt(args, "--model")
	effort = options._opt(args, "--effort")
	context_limit = options._opt(args, "--context-limit")
	reason = options._opt(args, "--model-reason") or options._opt(args, "--fable-reason")
	register_only = "--register-only" in args	# 10.10.0
	no_wd = "--no-work-dir" in args
	successor = "--continue" in args
	args = [x for x in args if x not in ("--register-only", "--no-work-dir", "--continue")]
	wd_opt = options._opt(args, "--work-dir")
	if "--out" in args and "--write" in args:
		sys.exit("--out and --write exclude each other")
	if "--out" in args:
		if checks._opt_value_missing(args, "--out", lambda v: bool(v) and not v.startswith("--")):
			sys.exit("--out requires a file path")
		args[args.index("--out")] = "--write"
	write = options._opt(args, "--write")
	if register_only and write:
		sys.exit("--register-only and --write exclude each other")
	if register_only and not reg:
		sys.exit("--register-only with --no-register does nothing")
	board, owner, continues = options._opt(args, "--board"), options._opt(args, "--from"), options._opt(args, "--continues")
	provider, repo, kind = options._opt(args, "--provider"), options._opt(args, "--repo"), options._opt(args, "--kind")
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
		briefs.brief_continue(job, model, owner, reg, _submod("ledger").parse_tasks(task) if task else None, provider=provider, reason=reason, write=write, kind=kind,
		               effort=effort, context_limit=context_limit)
		return
	briefs.brief(job, model, board, owner, reg, continues, _submod("ledger").parse_tasks(task) if task else None, provider=provider, reason=reason, repo=repo,
	      register_only=register_only, write=write, work_dir=wd_opt, no_work_dir=no_wd, kind=kind, effort=effort, context_limit=context_limit,
	      copy=copy, retry=retry)


def cmd_brief_check_launch(name, args):
	"""brief-check JOB [--file FILE] | brief-launch JOB [--file FILE] [--provider P]: check a brief, or check it and print the Agent input."""
	if not args:
		return table.NO_MATCH
	job = args.pop(0)
	path = options._opt(args, "--file")
	provider = options._opt(args, "--provider") if name == "brief-launch" else None
	if args:
		sys.exit(f"unknown argument(s) for {name}: " + " ".join(args))
	if name == "brief-launch":
		briefs.brief_launch(job, path, provider)
	else:
		bpath, _, _ = briefs.brief_check(job, path)
		print(f"{status_files.shown(bpath)}: OK (no placeholders)")
