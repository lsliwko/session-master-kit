"""Process list, adoption, status of all agents, waiting and archive."""
import functools
import os
import re
import signal
import sys
import time

from smk.base.binding import for_master
from smk.ledger import access
from smk.base import facts_cache
from smk.base import once
from smk.base import timefmt
from smk.base import task_waits
from smk.agents import closing
from smk.agents import devices
from smk.agents import native
from smk.agents import registry
from smk.agents import results
from smk.agents import status_files
from smk.agents import unregistered
from smk.agents import workdirs
from smk.agents import workflows
from smk.providers import registry as providers
from smk.session import handover
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.session import services
from smk.session import shared_queue
from smk.base import signals
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def adopt(master):
	"""Master takes over every live registered process; prints them."""
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = running.read_procs()
		live = []
		with processes.proc_table_snapshot():	# read after the registry: it holds every registered process that still runs
			for e in procs:
				if e.get("kind") == "agent":
					if registry.agent_state(e) != "DONE" and not e.get("archived"):
						if e.get("owner") == master and registry.agent_state(e) == "ORPHANED" and processes.session_pid():	# restarted session of the same master: re-own
							e["pid"], e["lstart"] = processes.session_pid(), processes.proc_start_time(processes.session_pid())
						live.append(e)
					continue
				if e.get("ended") and not processes.proc_alive(e) or processes.proc_ended(e):
					e["ended"] = e.get("ended") or timefmt.format_local()
				else:
					if e["owner"] != master:
						e.setdefault("adopted_from", []).append(e["owner"])
						e["owner"] = master
					live.append(e)
		running.write_procs(procs)
	return live


def _agent_tags(entry, state, cache):
	"""Text tags shared by procs and status-all."""
	tags = registry.unassigned_tag(entry)
	if registry.active_agent(entry, state):
		if entry.get("worker_pid"):
			tags += f" [worker pid {entry['worker_pid']}]"
		tags += "".join(f" [device: {name}]" for name in devices.devices_for_agent(entry, cache))
	if entry.get("wake"):
		tags += f" [{entry['wake']}]"
	return tags


LONG_GONE = 3 * 86400
ENDED = ("DONE", "FAILED", "PARTIAL", "BLOCKED", "CANCELLED", "STOPPED", "ORPHANED", "HANDOFF")


def waited_agents(ledger):
	"""Names of the agents an open task waits for."""
	return {name for block in ledger.t_load()[1] for name in re.findall(r"\bagent ([\w.\-]+)", ledger.wait_reason(block) or "")}


def long_gone(entry, state, waited, now):
	"""True for an agent which ended more than 3 days ago and for which no open task waits: the lists leave it out.
	A STATE outside ENDED (a living process, or one which cannot be checked) always stays, and so does an end of unknown time."""
	if state not in ENDED or entry.get("agent") in waited:
		return False
	stamps = [value if type(value) in (int, float) else timefmt.parse_local(value) for value in (entry.get("ended"), entry.get("worker_exit"))]
	path = status_files.status_abspath(entry)
	stamps.append(PC.safe_mtime(path) if path else 0)
	# the earliest: `ended` can be the time at which the registry first saw the end; never before the agent was added
	ended = min([t for t in stamps if t], default=0)
	ended = max(ended, timefmt.parse_local(entry.get("added")) or 0)
	return bool(ended) and now - ended > LONG_GONE


def procs_list(show_all=False):
	"""Print the registered processes and agents (state, owner, status file, copy folder, recent files); show_all adds finished ones."""
	for e in unregistered.sync_status_done():
		print(f"agent {e['agent']} {registry.agent_state(e)} (status file): {e.get('final')} -> master.py agent-done {e['agent']} --tokens N --model M --kind K (ledger)")
	procs = running.read_procs()
	if not procs:
		print("no registered processes")
	cache = {}
	resolved = [registry.agent_state(e) if e.get("kind") == "agent" else None for e in procs]
	proven = native.states(procs, master_lock.read_lock() or {}, [dict(state=st) if st else None for st in resolved],
	                       home.PROJECT, home.PROJECTS, providers, time.time())
	for index, e in enumerate(procs):
		tag = "[" + (status_files.entry_key(e) if e.get("kind") == "agent" else e.get("project_id", "home")) + "] " if home.PROJECTS else ""
		if e.get("archived") and not show_all:
			continue
		if e.get("kind") == "agent":
			st = proven.get(index) or resolved[index]
			if st == "DONE" and not show_all:
				continue
			sp = status_files.status_abspath(e)
			hint = " -> owner session gone: start a FRESH agent from its status file" if st == "ORPHANED" else status_files.handoff_hint(e) if st == "HANDOFF" else ""
			stamp = PC.safe_mtime(sp) if sp else 0.0	# 0.0: no file, also one moved away just now
			if st == "RUNNING" and stamp and time.time() - stamp > 3600:
				hint = " -> QUIET > 1 h: ask the owner session"
			if e.get("archived"):
				hint += f" [archived {e['archived']}]"
			mt = ""
			if stamp:
				mt = f", status file updated {int((time.time() - stamp) / 60)} min ago"
			session = f" (session pid {e['pid']})" if e.get("pid") else ""
			print(f"{tag}agent {e['agent']} {st}{_agent_tags(e, st, cache)} owner {e['owner']}{session}{mt}: {e['what']}{hint}")
			if e.get("status"):
				print(f"    status file: {status_files.shown(sp) if home.PROJECTS else e['status']}")
			from smk.copies import copies
			cp = for_master(copies, _submod).copy_path(e["agent"]) if os.path.isfile(os.path.join(home.STATE, "copies.json")) else None	# 10.10.0
			if cp:
				print(f"    copy: {cp}")
			if st == "RUNNING":
				rf = status_files.recent_files(e)
				if rf:
					print("    recent: " + ", ".join(f"{p} ({timefmt.ago(t)} ago)" for t, p in rf))
			continue
		up = processes.proc_alive(e)
		if not up and not show_all:
			continue
		state = "RUNNING" if up else f"ended {e.get('ended', '?')}"
		print(f"{tag}pid {e['pid']} {state} owner {e['owner']}{' (adopted from ' + ','.join(e['adopted_from']) + ')' if e.get('adopted_from') else ''}"
		      f"{' detached' if e.get('detached') else ' CHILD of a session (dies with it)'}: {e['what']}")
		for l in registry.tail(e["log"]) if e.get("log") else []:
			print(f"    log| {l}")
		if e.get("status"):
			print(f"    status file: {e['status']}")
	for line in workflows.lines(show_all):
		print(line)
	for line in services.status_lines():
		print(line)
	handover.handover_stale_line()


@once.reads(files=True)	# the task replay is shared by the two reads of the command and ends with it
@facts_cache.on()
def status_all(full=False):
	"""Print agents that need attention, or the detailed agent and status-file list."""
	from smk.base import suspension
	if suspension.active():
		print(suspension.notice())
	unregistered.sync_status_done(decorated=True)
	workflows.book()
	procs = running.read_procs()
	agents = [e for e in procs if e.get("kind") == "agent" and not e.get("archived")]
	ledger = access.current(_submod)
	closed = {ledger.t_num(t) for t in ledger.t_load()[2]}
	resolved = [(e, registry.execution.resolve(e, home.REPO, home.STATE, probe=processes.owner_state, locate=status_files.status_abspath)) for e in agents]
	rows = []
	active_paths = set()
	waited, now, hidden = waited_agents(ledger), time.time(), set()
	for e, facts in resolved:
		path = status_files._norm_status(e)
		st, line = facts["state"], facts["reason"] or facts["line"]
		if st == "DONE" and not full:
			continue
		if st == "RUNNING" and not re.match(r"^STATUS: (DONE|FAILED|PARTIAL|HANDOFF|BLOCKED)\b", facts["line"]) and time.time() - status_files._status_mtime(e) > 3600:
			st = "QUIET"
		active_paths.add(path)
		if not full and long_gone(e, st, waited, now):
			hidden.add(e["agent"])
			continue
		handoff_pending = st == "HANDOFF" and not (status_files.open_successors(e, procs)
		                  or registry._linked_tasks_closed(e.get("tasks"), closed))
		if not full and st == "HANDOFF" and not handoff_pending:
			continue
		hint = status_files.handoff_hint(e) if handoff_pending else ""
		if facts.get("wait"):
			# Keep the retry condition outside the clipped status-file excerpt.
			wait = task_waits.worker("", facts["wait"])
			line, hint = wait["reason"], " | retry when " + wait["retry_when"]
		rows.append((e, st, line, hint))
	helpers = {} if full else None
	reports = [r for r in status_files.unregistered_status_files(procs=procs, include_old_registered=True, helpers=helpers) if r[0] not in active_paths]
	if full:
		unregistered.unreg_lines(rows=reports)
	else:
		old = [r for r in reports if r[3] == "NO STATUS LINE" and now - r[1] > LONG_GONE and os.path.splitext(os.path.basename(r[0]))[0] not in waited]
		hidden.update(os.path.splitext(os.path.basename(r[0]))[0] for r in old)
		reports = [r for r in reports if r not in old]
	runs = workflows.lines(full)
	if not rows and not reports and not runs:
		print("no running agents")
	cache = {}
	for e, st, line, hint in rows:
		tags = _agent_tags(e, "RUNNING" if st == "QUIET" else st, cache)
		sp = status_files.status_abspath(e)
		stamp = PC.safe_mtime(sp) if sp else 0.0
		if stamp:
			if st == "DONE" and e.get("done") and not status_files._looks_finished(sp):
				st = "DONE NO STATUS LINE"
			row = f"{e['agent']} {st}{tags} ({e['owner']}), status {timefmt.ago(stamp)} old | {(line or status_files.status_last(sp))[:140]}{hint}"
			print(PC.terminal_text(row))
			if full:
				print(PC.terminal_text(f"    status file: {sp}"))
		else:
			path = sp if full else e.get("status")
			row = f"{e['agent']} {st}{tags} ({e['owner']}), no status file{' ' + path if path else ''}{' | ' + line[:140] if line else ''}{hint}"
			print(PC.terminal_text(row))
	for line in runs:
		print(line)
	free = [e for e, st, _, _ in rows if st in registry.execution.RESERVED + ("QUIET",) and not e.get("tasks")]
	if free:
		print(f"unassigned: {len(free)} of {sum(st in registry.execution.RESERVED + ('QUIET',) for _, st, _, _ in rows)} reserved agent(s) have no task (agent-add --from NAME AGENT WHAT --status FILE --task N)")
	if not full:
		proven = unregistered.finished_without_status(agents, closed, reports)
		unregistered.unreg_lines(rows=[r for r in reports if r[3] == "NO STATUS LINE" and r[0] not in proven])
	ledger.list_task_waits()
	ledger.print_unhandled_answers()
	if full:
		for primary, notes in sorted(helpers.items()):
			print(PC.terminal_text(f"{os.path.splitext(os.path.basename(primary))[0]} helper files: {', '.join(sorted(notes))}"))
		try:
			closing.close_lines()
		except Exception:
			pass
	for line in services.status_lines():
		print(PC.terminal_text(line))
	for line in shared_queue.status_lines(home.CONFIG.get("shared_queues")):
		print(PC.terminal_text(line))
	for line in ledger.copies_lines():
		print(PC.terminal_text(line))
	signals.show("status")
	if hidden:
		print(f"{len(hidden)} agent(s) which ended more than 3 days ago not shown (status-all --full)")
	if not full:
		print(f"{len(proven)} finished without a status line, {sum(r[3] == 'UNREGISTERED' for r in reports)} unregistered (status-all --full)")


def load_warnings(skip_agent=None):
	"""Warn about high 1-minute load or a configured heavy-agent count. Never blocks."""
	ld = processes.load_1min()
	if ld is None:
		print("# load check: no load average available on this system: skipped", file=sys.stderr)
	elif reason := processes.load_limit_reason(ld):
		print(f"WARNING: {reason}: start no further heavy agent now (wait, or lower the priority and run one heavy job)", file=sys.stderr)
	maxa = int(home.TOOLING.get("max_heavy_agents", 0))
	if maxa <= 0:
		return
	try:
		run = [e for e in running.read_procs() if e.get("kind") == "agent" and not e.get("archived") and e.get("agent") != skip_agent
		       and registry.agent_state(e) in registry.execution.RESERVED]
	except Exception:
		run = []
	if len(run) >= maxa:
		print(f"WARNING: {len(run)} agents registered RUNNING (limit {maxa} heavy agents): "
		      + ", ".join(e.get("agent", "?") for e in run[:8]) + " -> wait for one to finish", file=sys.stderr)


def archive(names=(), before=None, keep_dir=False, force=False):
	"""Mark agents archived (kept in the registry; procs/status-all/proc-wait skip them, `procs --all` shows them).
	names: agent names/ids; before: archive every ORPHANED agent added before this date (YYYY-MM-DD[ HH:MM]).
	A RUNNING agent is refused unless FORCE; the work folder of a job on the keep-list (keep_match) is never removed."""
	stamp = timefmt.format_local()
	done = []
	dirs = []
	matched = set()
	refused = []
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = running.read_procs()
		for e in procs:
			if e.get("kind") != "agent" or e.get("archived"):
				continue
			nm = e.get("agent", "")
			base = re.sub(r"-\d{8}$", "", nm)	# "job" also matches "job-YYYYMMDD"
			hit = nm in names or base in names or (e.get("agent_id") and e.get("agent_id") in names)
			if hit:
				matched.update(n for n in names if n in (nm, base, e.get("agent_id")))
			if not hit and before and e.get("added", "9999") < before and registry.agent_state(e) == "ORPHANED":
				hit = True
			if hit and not force and registry.agent_state(e) in registry.execution.RESERVED:
				refused.append(e["agent"])
				continue
			if hit:
				e["archived"] = stamp
				done.append(e["agent"])
				if e.get("work_dir"):
					dirs.append((e["agent"], e["work_dir"], e.get("status")))
		running.write_procs(procs)
	for agent in done:
		results.finish_agent(agent, "archived")
	missing = [n for n in names if n not in matched]
	print(f"archived {len(done)} agent(s): {', '.join(done) or '-'}" + (f"; not found/already archived: {', '.join(missing)}" if missing else ""))
	if refused:
		print(f"not archived (RUNNING, use --force): {', '.join(refused)}")
	if not keep_dir:
		try:
			keep, keep_error = (workdirs.keep_jobs(strict=True) if dirs else {}), None
		except Exception as ex:
			keep, keep_error = {}, str(ex) or type(ex).__name__
		for agent, d, status in dirs:
			if keep_error:
				print(f"work dir kept (keep-list failed: {keep_error}): {d}")
				continue
			with workdirs.deferred_removal(), open(master_lock.GUARD, "a+") as g:
				locking.lock_ex(g)
				line = _archive_refusal(agent, d, status, keep) or workdirs.remove_work_dir(d, job=agent)
			print(line)


def _archive_refusal(agent, d, status, keep):
	"""The line that says why the work folder D of the archived AGENT with the report STATUS stays, else None. The caller holds the guard:
	a run registered or a question asked since the archive mark counts. KEEP is the keep-list read before."""
	top = os.path.realpath(d)
	procs = running.read_procs()
	if running.PROCS in locking._STATE_UNREADABLE:
		return f"work dir kept (the process registry cannot be read): {d}"
	user = next((e.get("agent") for e in procs if e.get("kind") == "agent" and not e.get("archived")
	             and e.get("work_dir") and (os.path.realpath(e["work_dir"]) + os.sep).startswith(top + os.sep)), None)
	if user:
		return f"work dir kept (in use by {user}): {d}"
	try:
		now = workdirs.keep_jobs(strict=True)
	except Exception as ex:
		return f"work dir kept (keep-list failed: {str(ex) or type(ex).__name__}): {d}"
	names = [agent] + ([os.path.splitext(os.path.basename(status))[0]] if status else [])
	why = [r for name in names for held in (keep, now) for r in workdirs.keep_match(name, held)]
	return f"work dir kept (keep-list: {'; '.join(dict.fromkeys(why))}): {d}" if why else None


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
	ends = PC.EndWatch()
	while True:
		unregistered.sync_status_done()
		cutoff = time.time() - 6 * 3600	# an agent closed through its status file is announced once, also when another command noticed the end first
		newly = [e for e in running.read_procs() if e.get("kind") == "agent" and e.get("done_by") == "status file" and not e.get("announced")
		         and not e.get("archived") and (not pids or e["pid"] in pids) and (timefmt.parse_local(e.get("ended")) or 0) >= cutoff]
		if newly:
			with open(master_lock.GUARD, "a+") as g:
				locking.lock_ex(g)
				cur = running.read_procs()
				newly = [c for c in cur if c in newly]
				for c in newly:
					c["announced"] = timefmt.format_local()
				running.write_procs(cur)
			for e in newly:
				if not results._current_run(e["agent"], [e]):
					continue
				print(f"AGENT {e['agent']} {registry.agent_state(e)} (status file) ({e.get('owner')}): {e['what']} | {e.get('final')}")
				print(f"    -> read status file {e['status']}; master.py agent-done {e['agent']} --tokens N --model M --kind K")
				signals.emit("proc_end", kind="agent", pid=e.get("pid"), agent=e.get("agent"), owner=e.get("owner"), what=e.get("what"),
				             state=registry.agent_state(e), status=e.get("status"), final=e.get("final"), status_path=e.get("status"), run_id=e.get("run_id"))
			return
		procs = running.read_procs()
		watch = [e for e in procs if (not pids or e["pid"] in pids) and not e.get("ended") and not e.get("archived")
		         and not (e.get("handoff_seen") and e["handoff_seen"] == status_files._status_mtime(e))]	# each handoff is announced once
		ended = [e for e in watch if (registry.agent_state(e) not in registry.execution.RESERVED if e.get("kind") == "agent" else processes.proc_ended(e))]
		if pids and not watch:
			ended = [{"pid": p, "what": "(unregistered)", "owner": "?"} for p in pids if processes.proc_ended({"pid": p})]
		if ended or not (watch or pids):	# a live unregistered pid is waited for
			with open(master_lock.GUARD, "a+") as g:
				locking.lock_ex(g)
				cur = running.read_procs()
				for e in cur:
					if e.get("kind") != "agent" and not e.get("ended") and processes.proc_ended(e):
						e["ended"] = timefmt.format_local()
					elif e.get("kind") == "agent" and e in ended and registry.agent_state(e) == "HANDOFF":
						e["handoff_seen"] = status_files._status_mtime(e)
				running.write_procs(cur)
			for e in cur:
				if e.get("kind") == "agent" and not e.get("ended") and registry.agent_state(e) == "ORPHANED":
					results.finish_agent(e.get("agent"), "orphaned", expected=e)
			for e in ended:
				if e.get("kind") == "agent":
					if e.get("run_id") and not results._current_run(e["agent"], [e]):
						continue
					print(f"AGENT {e['agent']} {registry.agent_state(e)} ({e.get('owner')}): {e['what']}"
					      f"{' -> start a FRESH agent from its status file' if registry.agent_state(e) == 'ORPHANED' else status_files.handoff_hint(e) if registry.agent_state(e) == 'HANDOFF' else ''}")
				else:
					print(f"ENDED pid {e['pid']} ({e.get('owner')}): {e['what']}")
				for l in registry.tail(e.get("log"), 5) if e.get("log") else []:
					print(f"    log| {l}")
				if e.get("status"):
					print(f"    -> read status file {e['status']}")
				ag = e.get("kind") == "agent"
				signals.emit("proc_end", kind="agent" if ag else "proc", pid=e.get("pid"), agent=e.get("agent"), owner=e.get("owner"),
				             what=e.get("what"), state=registry.agent_state(e) if ag else "ENDED", status=e.get("status"), log=e.get("log"),
				             status_path=e.get("status"), log_path=e.get("log"), **({"run_id": e["run_id"]} if ag and e.get("run_id") else {}))
			if not watch:
				print("nothing to watch (register processes/agents first, then start proc-wait again: re-arm)")
			return
		# An agent is over when its launcher has recorded the end, just after the end of its worker.
		ends.wait([*pids, *(e.get(field) for e in watch for field in ("pid", "worker_pid", "launcher_pid"))], 30)


def agent_live_signs(e, window, commands=None):
	"""Reasons an agent registered as E is still working although its status file is quiet: a registered live process of its owner or
	naming the agent, a process whose command line names its job folder (`tools/<job>/`, `agents/<job>`) or the status file
	(not the process of another project with a job of the same name), or a file
	under tools/<job>/ (or named in its status file) changed within WINDOW seconds. Empty list = no sign of life.
	COMMANDS() gives the process table instead of a read of its own."""
	name = e.get("agent") or ""
	stem = os.path.splitext(os.path.basename(e.get("status") or ""))[0]
	jobs = [j for j in {name, stem} if j]
	signs = []
	for p in running.read_procs():
		if p.get("kind") == "agent" or p.get("ended") or not processes.proc_alive(p):
			continue
		blob = "%s %s %s" % (p.get("what") or "", p.get("log") or "", p.get("status") or "")
		if any(j in blob for j in jobs) or (e.get("status") and e["status"] == p.get("status")):
			signs.append("registered process pid %s" % p.get("pid"))
	needles = ["tools/%s/" % j for j in jobs] + ["agents/%s" % j for j in jobs] + status_files.status_names(e)
	if needles:
		folders = None
		for row in (commands or processes.command_rows)():
			line = row["cmd"]
			if any(n in line for n in needles) and not any(w in line for w in ("master.py", "ps -axo")):
				folders = folders or PC.folder_forms(workdirs.own_folders([os.path.expanduser(e[k]) for k in ("work_dir", "workdir", "cache") if isinstance(e.get(k), str) and e[k]]))
				if PC.row_in_folders(row, folders) is False:
					continue
				signs.append("running command: %s" % line.strip()[:80])
				break
	now = time.time()
	for key in ("transcript", "output", "log", "cache", "workdir", "work_dir"):
		path = e.get(key)
		try:
			if isinstance(path, str) and path:
				path = os.path.expanduser(path)
				t = os.path.getmtime(path if os.path.isabs(path) else os.path.join(home.PROJECT, path))
				if now - t < window:
					signs.append("%s changed %d min ago" % (key, (now - t) // 60))
		except (OSError, ValueError):
			pass
	try:
		for t, path in status_files.recent_files(e, 1):
			if now - t < window:
				signs.append("file changed %d min ago: %s" % ((now - t) // 60, path))
	except Exception:
		pass
	return signs


def _watchdog_tasks():
	"""Read once per watchdog check: {task: (snooze deadline, time of the last progress update)} of the running tasks (0 = none)."""
	access.current(_submod)
	from smk.ledger import progress
	number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
	return {r["task_id"]: (number(r.get("snooze_until")), number(r.get("updated_at"))) for r in progress.rows() if r["state"] == "in_progress"}


def active_child(e, rows, registered):
	"""Find the deepest live process of this job and the oldest runtime in its process tree."""
	by_pid = {r["pid"]: r for r in rows}
	roots = set()
	for key in ("launcher", "worker"):
		row = by_pid.get(e.get(key + "_pid"))
		if row and processes.same_start(e.get(key + "_lstart"), row.get("start")):
			roots.add(row["pid"])
	job = e["agent"]
	for p in registered:
		row = by_pid.get(p.get("pid"))
		if p.get("kind") != "agent" and not p.get("ended") and row and processes.same_start(p.get("lstart"), row.get("start")):
			if any(job in str(p.get(k) or "") for k in ("what", "log", "status")):
				roots.add(row["pid"])
	folders = None
	for row in rows:
		cmd = row["cmd"]
		if any(PC.names_path(cmd, path) for path in ("agents/" + job, "tools/" + job, e.get("status") or "")):
			folders = folders or PC.folder_forms(workdirs.own_folders([e.get("work_dir")]))
			if "master.py" not in cmd and PC.row_in_folders(row, folders) is not False:
				roots.add(row["pid"])
	if not roots and e.get("work_dir"):
		work_dir = PC.folder_forms([e["work_dir"]])
		for row in rows:
			if "master.py" not in row["cmd"] and PC.row_in_folders(row, work_dir) is True:
				roots.add(row["pid"])
	tree = PC.descendant_rows(rows, roots)
	if not tree:
		return None, 0
	deepest = max(tree, key=lambda item: (item[0], item[1]["age"]))[1]
	return deepest, max(row["age"] for _depth, row in tree)


def _log_written(e, since):
	"""True when the log registered for agent E was written after SINCE."""
	try:
		return os.path.getmtime(e["log"]) > since
	except (KeyError, TypeError, OSError):
		return False


@once.reads(files=True)	# one listing of each status folder for all agents of the registry
def agents_stalled(minutes=None):
	"""Watchdog: [(agent, why, key)] for RUNNING agents with no status file for MINUTES (default TOOLING["watchdog_minutes"], else task_loop stall_seconds, 1200 s) since
	registration, or whose status file has no new line for MINUTES. A quiet status file is NOT reported while the agent shows live signs
	(agent_live_signs: running processes, recently changed work files) until TOOLING["watchdog_live_minutes"] (default 60) have passed.
	A process tree older than 45 minutes is reported when the agent reported nothing for 45 minutes either and its registered log was not
	written in that time. A new status line or a progress note on one of its tasks restarts both timers; a WAITING agent (`STATUS: WAITING <what>`, or a lock wait of the launcher) is never reported.
	The key changes when the status file changes or a task snooze expires."""
	if minutes is None:
		minutes = home.TOOLING.get("watchdog_minutes") or (home.CONFIG.get("task_loop") or {}).get("stall_seconds", 1200) / 60.0
	minutes = float(minutes)
	live_limit = max(float(home.TOOLING.get("watchdog_live_minutes", 60)), minutes)
	now = time.time()
	tasks = None
	out = []
	registered = running.read_procs()
	rows = None
	commands = functools.cache(processes.command_rows)	# one process table for all quiet agents
	for e in registered:
		if e.get("kind") != "agent" or not registry.execution.may_run(e):
			continue
		st = registry.agent_state(e)
		if st not in registry.execution.RESERVED or st == "WAITING":
			continue
		since = timefmt.parse_local(e.get("added"), "%Y-%m-%d %H:%M:%S")
		if since is None:
			continue
		sp = status_files.status_abspath(e)
		mt = (PC.safe_mtime(sp) or None) if sp else None
		last = mt if mt is not None else since	# the last report: status line (else registration) or (below) progress note
		until = 0
		child, age = None, 0
		if now - since > 45 * 60 or now - last >= minutes * 60:
			linked = [t for t in e["tasks"] if isinstance(t, int)] if isinstance(e.get("tasks"), list) else []
			if linked and tasks is None:
				tasks = _watchdog_tasks()
			until = max((tasks.get(t, (0, 0))[0] for t in linked), default=0)
			last = max([last] + [tasks.get(t, (0, 0))[1] for t in linked])
			if rows is None:
				rows = PC.list_processes()
			child, age = active_child(e, rows, registered)
		detail = ("; deepest active child pid %s (%d min): %s" %
		          (child["pid"], child["age"] // 60, " ".join(child["cmd"].split())[:60])) if child else ""
		if age > 45 * 60 and now - last > 45 * 60 and not _log_written(e, now - 45 * 60):
			out.append((e["agent"], "WARNING: active process tree running >45m (%d min)%s" % (age // 60, detail),
			            "%s@overrun@%s" % (e["agent"], e.get("run_id") or since)))
			continue
		if st not in ("RUNNING", "UNKNOWN", "REGISTERED"):
			continue
		if st == "UNKNOWN" and e.get("done") and rows:
			# A protected PID may still expose a start token proving that the worker has exited.
			pid, start = e.get("worker_pid"), e.get("worker_lstart")
			if type(pid) is int and pid > 1 and isinstance(start, str) and start.strip() not in ("", "0"):
				current = next((r.get("start") for r in rows if r["pid"] == pid), None)
				if isinstance(current, str) and current.strip() not in ("", "0") and not processes.same_start(start, current):
					continue
		if mt is not None:
			if now - last >= minutes * 60:
				if until > now:
					continue
				live = agent_live_signs(e, minutes * 60, commands)
				if live and now - last < live_limit * 60:
					continue
				why = "status file has no new line for %d min" % ((now - last) // 60)
				key = "%s@%d" % (e["agent"], last)
				out.append((e["agent"], why + detail, f"{key}@{until}" if until else key))
		elif now - last >= minutes * 60:
			out.append((e["agent"], "no status file %d min after start%s" % ((now - since) // 60, detail), "%s@none" % e["agent"]))
	return out


LEFTOVER_SCAN_SECONDS = 300	# the process table is scanned for leftovers of finished agents at most this often


def _start_command(cmd, wd):
	"""Recognize the launch scripts, without exempting other children of the worker."""
	command = cmd.replace('"', "").replace("'", "")
	if re.search(re.escape(os.path.join(wd, "start.sh")) + r"(?=\s|[;&|]|$)", command):
		return bool(re.match(r"^(?:\S*/)?-?(?:ba|z|k)?sh\s", command))
	return bool(re.match(r"^(?:\S*/)?[Pp]ython[\d.]*\s+(?:-\S+\s+)*(?:[^\s]*/)?(?:[\w-]+-agent\.py|agent_run\.py|master\.py\s+agent-run)(?:\s|$)", command))


def leftover_programs(now=None):
	"""Watchdog: [(agent, why, key)] for programs that still run from the work folder of an agent that finished (its command line names
	that folder): report only, nothing is stopped. The process table is read at most every LEFTOVER_SCAN_SECONDS; a folder an active
	agent uses again is skipped, and so is every process in the tree of a running launcher or worker of an agent that has not finished. Systems without a readable process table (Windows) report nothing."""
	now = time.time() if now is None else now
	sf = PC.state_files()
	path = os.path.join(home.STATE, "watchdog-leftovers.json")
	if 0 <= now - (sf.read_json(path, {}, dict).get("time") or 0) < LEFTOVER_SCAN_SECONDS:
		return []
	try:
		sf.write_file(path, '{"time": %s}' % now)
	except OSError:
		pass
	finished, active, live = [], set(), []
	for e in running.read_procs():
		wd = e.get("work_dir")
		if e.get("kind") != "agent":
			continue
		done = e.get("archived") or registry.agent_state(e) == "DONE"
		if not done:
			live += [(e.get(k + "_pid"), e.get(k + "_lstart")) for k in ("launcher", "worker")]
		if not isinstance(wd, str) or not os.path.isabs(wd):
			continue
		if done:
			ended = timefmt.parse_local(e.get("ended")) or PC.safe_mtime(status_files.status_abspath(e) or "")
			finished.append((e["agent"], wd, ended))
		else:
			active.add(PC.path_key(wd))
	finished = [(a, wd, ended) for a, wd, ended in finished if PC.path_key(wd) not in active]
	if not finished:
		return []
	mine = {os.getpid(), os.getppid()}
	rows = processes.command_rows()
	by_pid = {r["pid"]: r for r in rows}
	roots = {pid for pid, start in live if start and pid in by_pid and processes.same_start(start, by_pid[pid].get("start"))}
	mine.update(r["pid"] for _depth, r in PC.descendant_rows(rows, roots))
	out, keys = [], [(agent, wd, ended, PC.path_key(wd)) for agent, wd, ended in finished]
	parents = {key.rpartition("/")[0] for _, _, _, key in keys}	# a command which names a folder names its parent
	if len(parents) > 32:	# many unrelated places: the test would cost more than it saves
		parents = {""}
	for r in rows:
		cmd = r.get("cmd") or ""
		if r.get("pid") in mine:
			continue
		text = PC.posix_path(cmd)
		lower = text.lower()
		if not any(parent in text or parent in lower for parent in parents):
			continue
		for agent, wd, ended, key in keys:
			# thousands of finished folders for each process: names_path() is asked only when the folder's key is in the command line
			if (key in text or key in lower) and PC.names_path(cmd, wd):
				if 0 <= now - ended < 300 and _start_command(cmd, wd):
					continue
				out.append((agent, "finished, but pid %s still runs from its work folder (%s)" % (r["pid"], " ".join(cmd.split())[:60]),
				            "%s@leftover:%s:%s" % (agent, r["pid"], r.get("start"))))
				break
	return out


def watchdog_lines(minutes=None, mark=True):
	"""T80: one line per stalled agent, each only ONCE per state (STATE/watchdog.json); for the master's prompt hook / task-loop push."""
	path = os.path.join(home.STATE, "watchdog.json")
	try:
		unregistered.forward_done_reports()	# finished agents: report to the current master once
	except Exception:
		pass
	if mark:
		workflows.book()
	rules = {r["id"]: r for r in signals.nudge_rows(home.CONFIG, home.P.saved_settings(home.STATE, home.CONFIG))}
	if rules and not rules["watchdog"]["enabled"]:
		return []
	if rules and minutes is None and not home.TOOLING.get("watchdog_minutes"):
		minutes = rules["stalled"]["seconds"] / 60.0
	stalled = agents_stalled(minutes)
	try:
		stalled += leftover_programs() if mark else []
	except Exception:
		pass
	lines = []

	def update(seen):
		"""Collect the stalled agents not announced yet (and record them when MARK)."""
		fresh = {}
		for agent, why, key in stalled:
			if key not in seen:
				fresh[key] = time.time()
				lines.append("WATCHDOG %s: %s" % (agent, why))
		if fresh and mark:
			seen.update(fresh)
			return dict(sorted(seen.items(), key=lambda kv: kv[1])[-200:])
		return None
	sf = PC.state_files()
	try:
		if mark:
			locking.locked_json_update(path, update, wait=sf.HOOK_WAIT)
		else:
			update(sf.read_json(path, {}, dict))
	except sf.LockTimeout:
		pass	# nothing was recorded: the next call announces it
	except Exception:
		if not lines:	# state dir unwritable: still report
			update(sf.read_json(path, {}, dict))
	return lines
