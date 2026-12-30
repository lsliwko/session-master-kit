"""Closing of finished agents' status."""
import math
import os
import re
import sys
import time

from smk.ledger import access
from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import registry
from smk.agents import status_files
from smk.agents import unregistered
from smk.agents import workdirs
from smk.session import home
from smk.session import locking
from smk.session import processes
from smk.session import running
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def close_status(job, reason, quiet=False):
	"""Append a dated close entry and STATUS: DONE. Return whether the file changed."""
	p = job if os.path.isfile(job) else status_files.find_status(job)
	sdir = status_files.status_dir(status_files.file_project(os.path.abspath(p)) or "home")
	if not os.path.isfile(p):
		raise KitError("close-status: no status file %s" % status_files.shown(p))
	if not home.under(os.path.abspath(p), sdir) or not home.under(os.path.realpath(p), os.path.realpath(sdir)):
		raise KitError("close-status: %s is not inside the status folder %s" % (status_files.shown(p), status_files.shown(sdir)))
	if status_files._looks_finished(p):
		if not quiet:
			print("close-status: %s already ends with a STATUS line: unchanged" % status_files.shown(p))
		return False
	with PC.protected_append(p, create=False) as f:
		f.seek(max(0, f.seek(0, os.SEEK_END) - 8192))
		raw = f.read(8192)
		nl = "\r\n" if b"\r\n" in raw else "\n"
		lead = "" if not raw or raw.endswith(b"\n") else nl
		f.write((lead + "- %s closed by the master (close-status): %s%sSTATUS: DONE%s" % (timefmt.format_local(fmt="%Y-%m-%d %H:%M"), reason, nl, nl)).encode())
	if not quiet:
		print("closed %s (STATUS: DONE)" % status_files.shown(p))
	return True


def close_proven_statuses(dry):
	"""Close reports backed by a recorded result and closed tasks. The caller holds the registry lock."""
	procs = running.read_procs()
	reports = status_files.unregistered_status_files(procs=procs, include_old_registered=True)
	closed, warnings = set(), []
	ledger = access.current(_submod)
	proven = unregistered.finished_without_status(procs, {ledger.t_num(t) for t in ledger.t_load()[2]}, reports)
	if not proven:
		return closed, warnings
	try:
		keep = workdirs.keep_jobs(strict=True)
	except Exception as ex:
		return closed, ["no report closed: keep-list failed (%s)" % ex]
	folders = [folder for _, folder in status_files.status_dirs()]
	sroots = [os.path.realpath(folder) for folder in folders]
	entries = status_files._status_entries(procs)
	held_parents = {status_files._status_parent(os.path.join(folder, job + ".md"), entries) for folder in folders for job in keep}
	live_paths, live_names, live_details = set(), set(), []
	with processes.proc_table_snapshot():	# one process-table read for all registered PIDs
		for e in procs:
			for field in ("pid", "launcher_pid", "worker_pid"):
				pid = e.get(field)
				start = e.get(field.replace("pid", "lstart"))
				if pid and (not processes.proc_ended(dict(pid=pid, lstart=start)) if start else PC.pid_alive(pid) is not False):
					if e.get("status"):
						path = status_files._norm_status(e)
						live_paths.add(os.path.realpath(status_files._status_parent(path, entries) or path))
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
		if p in held_parents or workdirs.keep_match(job, keep) or workdirs.keep_match(stem, keep) or os.path.islink(p) or not any(home.under(resolved, sroot) for sroot in sroots):
			continue
		try:
			if dry or close_status(p, "recorded agent result and all linked tasks closed", quiet=True):
				closed.add(p)
		except (OSError, KitError, SystemExit) as ex:
			warnings.append("could not close %s: %s" % (status_files.shown(p), ex))
	return closed, warnings


_OLD_FINAL = re.compile(r"(?i)\bstatus:?\s*\**\s*(done|failed|partial)\b")


def close_candidates(days=None):
	"""9.6.0. Status files changed in the last
	TOOLING["close_scan_days"] days (default 14) without a final STATUS line and without a RUNNING registry entry, where the work
	looks over: a DONE task in the tasks file names the job, or the file has been quiet for over 24 h. -> [(job, path, [why])]."""
	days = float(home.TOOLING.get("close_scan_days", 14)) if days is None else days
	entries = status_files._status_entries(running.read_procs())
	try:
		done = access.current(_submod).t_load()[2]
	except Exception:
		done = []
	now = time.time()
	out = []
	for p in status_files.status_globs():
		if status_files._status_parent(p, entries):
			continue
		try:
			t = os.path.getmtime(p)
		except OSError:
			continue
		if now - t > days * 86400 or status_files._looks_finished(p):
			continue
		tail = [l.strip() for l in status_files._status_lines(p) if l.strip()][-3:]
		if any(_OLD_FINAL.search(l) for l in tail):
			continue	# older files end with "Status: DONE" / "## Status: DONE ..." (before the STATUS: rule): finished
		es = entries.get(os.path.normpath(p), [])
		if any(not e.get("archived") and registry.agent_state(e) in registry.execution.RESERVED for e in es):
			continue
		if es and all(e.get("archived") for e in es):
			continue
		job = os.path.splitext(os.path.basename(p))[0]
		why = []
		for e in done:
			if re.search(r"(?<![\w-])(" + re.escape(job) + "|" + re.escape(workdirs._job_key(job)) + r")(?![\w-])", e) and len(workdirs._job_key(job)) >= 6:
				why.append("T%d done" % access.current(_submod).t_num(e))
		if now - t > 86400 and not status_files.status_handoff(p):	# a handed-off job waits for its successor
			why.append("quiet %d h" % ((now - t) // 3600))
		if why:
			out.append((job, p, why))
	return sorted(out, key=lambda x: PC.safe_mtime(x[1]), reverse=True)	# a file may be moved away while this runs


def _nag_once(rows):
	"""T80: rows [(job, ...)] not announced in the last 24 hours; records the announcement in STATE/close-nag.json (best effort)."""
	path = os.path.join(home.STATE, "close-nag.json")
	now = time.time()
	fresh = []

	def update(seen):
		"""Pick the rows not announced within 24 hours and record them."""
		fresh.extend(r for r in rows if now - seen.get(r[0], 0) > 24 * 3600)
		if not fresh:
			return None
		for r in fresh:
			seen[r[0]] = now
		return {k: v for k, v in seen.items() if now - v < 7 * 86400}
	sf = PC.state_files()
	try:
		locking.locked_json_update(path, update)
	except sf.LockTimeout:
		pass	# nothing was recorded: the next call announces it
	except Exception:
		if not fresh:
			update(sf.read_json(path, {}, dict))
	return fresh


def _close_one(job, path, why, reason, dry):
	"""Close one file of a list, in a dry run only say so. A file that cannot be written is one warning. Return whether it is (would be) closed."""
	if dry:
		print("would close %s%s (%s)" % (status_files.project_tag(path), job, ", ".join(why)))
		return True
	try:
		return close_status(path, reason)
	except (OSError, KitError) as ex:
		print("WARNING: could not close %s: %s" % (status_files.shown(path), ex), file=sys.stderr)
		return False


def close_auto(dry=False):
	"""T80: close-status --auto: close every candidate whose task is done or whose last line starts a report label (DONE:/CHECKS:/.../COST:)."""
	n = 0
	for j, p, w in close_candidates():
		last = [l.strip() for l in status_files._status_lines(p) if l.strip()][-1:] or [""]
		if not (any(x.endswith("done") for x in w) or re.match(r"^\W*(%s)\W*:" % "|".join(status_files._REPORT_LABELS), last[0], re.I)):
			continue
		n += _close_one(j, p, w, "auto-closed: work over (task done or report written)", dry)
	print("%s %d status file(s)" % ("would close" if dry else "closed", n))
	return n


def _close_name(job, path):
	"""JOB as close-status takes it for the file PATH: the full path when the name alone would lead to another file."""
	try:
		return job if PC.path_key(status_files.find_status(job)) == PC.path_key(path) else PC.posix_path(path)
	except KitError:	# several projects have the name
		return PC.posix_path(path)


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
		      % (len(rows), " | ".join('master.py close-status %s "why"' % _close_name(j, p) for j, p, w in rows[:3]))
		      + (" ... (all: master.py close-status --list; close them all: close-status --all \"why\")" if len(rows) > 3 else ""))
		return len(rows)
	show = int(home.TOOLING.get("close_show", 10)) if show is None else show
	for j, p, w in rows[:show]:
		print('%s%s NO STATUS LINE (%s) | %s -> master.py close-status %s "reason"' % (status_files.project_tag(p), j, ", ".join(w), status_files.status_last(p)[:90], _close_name(j, p)))
	if len(rows) > show:
		print("... %d more status files without a STATUS line whose work looks over: master.py close-status --list" % (len(rows) - show))
	return len(rows)


def close_all(reason, min_hours=24.0, dry=False):
	"""9.7.0: close-status for every close_candidates() row not updated for MIN_HOURS or more. Returns how many."""
	if not math.isfinite(min_hours):	# NaN compares false with every age: everything would be closed
		raise KitError("close-status: --min-hours needs a finite number")
	now = time.time()
	n = 0
	for j, p, w in close_candidates():
		try:
			age = now - os.path.getmtime(p)
		except OSError:
			continue	# moved or removed since the list was made
		if age < min_hours * 3600:
			continue
		n += _close_one(j, p, w, reason, dry)
	print("%s %d status file(s)" % ("would close" if dry else "closed", n))
	return n
