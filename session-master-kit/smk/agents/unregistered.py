"""Status files without a registered agent and forwarding of their reports."""
import os
import sys
import time

from smk.base.binding import for_master
from smk.base import timefmt
from smk.base.errors import KitError
from smk.agents import registry
from smk.agents import results
from smk.agents import status_files
from smk.session import file_locks
from smk.session import home
from smk.session import inbox
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def sync_status_done(decorated=True):
	"""Mark agents whose latest STATUS is DONE, FAILED or PARTIAL and return the newly marked entries."""
	procs = running.read_procs()
	try:
		owners = {l.get("owner") for l in file_locks.read_file_locks(prune=False).values() if isinstance(l, dict)} - {None, ""}
	except (OSError, KitError):	# not known now: nothing is released, the next call looks again
		owners = set()
	for e in procs:	# claims left behind when the lease was missed after the agent was marked done
		if e.get("kind") == "agent" and e.get("done"):
			for n in {e.get("agent"), e.get("agent_id")} & owners:
				results._agent_done_unlock_files(n, [e])
	with processes.ps_snapshot():	# one process-table read for all launcher checks instead of one `ps -p` each
		cand = [e for e in procs if e.get("kind") == "agent" and not e.get("done") and not e.get("archived")
		        and not registry.foreground_launcher_alive(e) and status_files.status_final(e, decorated)
		        and registry.agent_state(e) not in registry.execution.RESERVED]
	if not cand:
		return []
	newly = []
	for e in cand:
		newly += results.finish_agent(e.get("agent"), "status file", decorated=decorated, expected=e)
	try:
		forward_done_reports(decorated=decorated)	# the current master gets the report once, also when the owner session is no longer master
	except Exception:
		pass
	return newly


def forward_done_reports(hours=6, decorated=False):
	"""Post the final report of each agent whose latest STATUS is final (changed within HOURS) to the inbox of the
	CURRENT master, once per agent (registry marker `reported`, set after the post; `reporting` = time of a post in progress, a claim older than 120 s is taken over, so a process killed before its post loses no report). Nothing is posted when the agent's owner is the current master (it
	sees the report through proc-wait/status-all itself) or when no live named master exists; the marker is set in those cases too.
	Return the number of posts."""
	now = time.time()
	cand = []
	with processes.ps_snapshot():	# one process-table read for all launcher checks
		live = [e for e in running.read_procs() if not (e.get("kind") != "agent" or e.get("archived") or e.get("reported") or
		        (e.get("done") and e.get("done_by") != "status file") or	# closed by agent-done: the owner has handled the report
		        registry.foreground_launcher_alive(e) or not status_files.status_final(e, decorated)
		        or registry.agent_state(e) in registry.execution.RESERVED)]
	for e in live:
		if now - float(e.get("reporting") or 0) < 120:
			continue	# another process is posting it
		sp = status_files.status_abspath(e)
		try:
			if now - os.path.getmtime(sp) > hours * 3600:
				continue
		except Exception:
			continue
		cand.append(e)
	if not cand:
		return 0
	claimed = []
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = running.read_procs()
		for e in procs:
			if e in cand and not e.get("reported") and now - float(e.get("reporting") or 0) >= 120:
				e["reporting"] = now
				claimed.append(dict(e))
		if claimed:
			running.write_procs(procs)
	def settle(entries, sent):
		"""Clear the `reporting` claim of ENTRIES; SENT entries get the `reported` marker, the others are retried by the next call."""
		with open(master_lock.GUARD, "a+") as g:
			locking.lock_ex(g, PC.state_files().COMMAND_WAIT)	# also in a hook: a claim left in place would hold the report back for 120 s
			procs = running.read_procs()
			for e in procs:
				if e.get("reporting") == now and any(e.get("agent") == c.get("agent") and e.get("status") == c.get("status")
				                                   and e.get("run_id") == c.get("run_id") for c in entries):
					e.pop("reporting", None)
					if sent:
						e["reported"] = timefmt.format_local()
			running.write_procs(procs)

	lock = master_lock.read_lock()
	master = (lock or {}).get("name")
	if not lock or processes.owner_state(lock) != "alive" or not master:
		settle(claimed, True)
		return 0
	import io
	posted = 0
	failed = []
	sent = []
	for e in claimed:
		if not results._current_run(e["agent"], [e]):
			continue
		if e.get("owner") == master:
			sent.append(e)
			continue
		final = status_files.status_final(e, decorated)
		if not final:	# the line is gone again: the next call looks
			failed.append(e)
			continue
		text = "AGENT %s %s (owner %s): %s\n%s" % (e.get("agent"), final.replace("STATUS: ", ""),
		                                           e.get("owner"), e.get("status"), status_files.done_report_text(e))
		saved, sys.stdout = sys.stdout, io.StringIO()
		err = None
		try:
			options = {"project_id": e["project_id"]} if home.PROJECTS else {}
			if e.get("run_id"):
				options["report"] = e
			if inbox.post("agent-report", text, **options) is None:
				failed.append(e)
				continue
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


def finished_without_status(agents, closed_tasks, reports):
	"""Map status files to done agents with a recorded result and only closed linked tasks."""
	paths = {p for p, _, _, kind in reports if kind == "NO STATUS LINE"}
	if not paths or not closed_tasks:
		return {}
	try:
		ledger_rows = registry.agent_runs()
	except OSError as ex:
		print("WARNING: could not read recorded agent results: %s" % ex, file=sys.stderr)
		ledger_rows = []
	runs = {}
	for row in ledger_rows:
		key = (row.get("project_id", "home"), row.get("agent"))
		runs[key] = row
		if row.get("run_id"):
			runs[key + (row["run_id"],)] = row
	finished = {}
	from smk.usage import agent_metadata
	known = for_master(agent_metadata, _submod).known
	latest = {status_files._norm_status(e): e for e in agents if e.get("kind") == "agent" and not e.get("archived")}
	for path, e in latest.items():
		if path not in paths or not e.get("done"):
			continue
		line = PC.latest_agent_status(path, decorated=True)
		if line and (not line.startswith("STATUS:") or line.startswith("STATUS: HANDOFF") or status_files.STATUS_FINAL.match(line)):
			continue
		key = (e.get("project_id", "home"), e.get("agent"))
		run_id = e.get("run_id")
		run = runs.get(key + (run_id,) if run_id else key, {})
		if run and not run_id and run.get("time") and e.get("added") and run["time"] < e["added"]:
			continue
		tasks = set(e.get("tasks") or ()) | set(run.get("tasks") or ())
		if known(e.get("result"), run.get("result")) and registry._linked_tasks_closed(tasks, closed_tasks):
			finished[path] = e
	return finished


def unreg_lines(claim_view=False, rows=None):
	"""Print the unregistered / no-STATUS status files (status-all: one line each; claim: one summary line). Returns how many."""
	rows = status_files.unregistered_status_files() if rows is None else rows
	if not rows:
		return 0
	stem = lambda p: os.path.splitext(os.path.basename(p))[0]
	if claim_view:
		unreg = [stem(p) for p, t, q, k in rows if k == "UNREGISTERED"]
		nost = [stem(p) for p, t, q, k in rows if k != "UNREGISTERED"]
		quiet = [stem(p) for p, t, q, k in rows if q]
		print(PC.terminal_text(f"UNREGISTERED: {len(unreg)} agent status file(s) changed in 24 h without a final STATUS line and not in the registry"
		      + (": " + ", ".join(unreg[:12]) + (" ..." if len(unreg) > 12 else "") if unreg else "")
		      + (f"; marked done but NO STATUS LINE: {', '.join(nost[:12])}" if nost else "")
		      + (f"; QUIET > 1 h: {', '.join(quiet[:12])}" if quiet else "") + " -> `master.py status-all`; register live ones with agent-add"
		      + (f"; after checking their results close the dead ones: `master.py archive {' '.join(nost[:12])}`" if nost else "")))
		return len(rows)
	for p, t, q, k in rows:
		tag = status_files.project_tag(p)
		rel = status_files.shown(p)
		how = (f"not in the registry: `master.py agent-add --from OWNER JOB \"what\" --status {rel}`" if k == "UNREGISTERED" else
		       "registry says done, but the agent never wrote its STATUS line: died silently? check its result, start a fresh agent if needed")
		line = PC.latest_agent_status(p, decorated=True) or status_files.status_last(p)
		label = "DONE " if k == "NO STATUS LINE" else "QUIET > 1 h " if q else ""
		print(PC.terminal_text(f"{tag}{stem(p)} {label}{k} ({how}), status {timefmt.ago(t)} old | {line[:140]}"))
	return len(rows)
