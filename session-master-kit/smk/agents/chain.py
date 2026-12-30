"""Chains of agent jobs: a launcher starts the next job when the one before ended well, and the master wakes once at the end."""
import os
import re

from smk.base.binding import for_master
from smk.agents import status_files
from smk.base import platform_compat as PC
from smk.base.flat import submod
from smk.session import batching, disk_guard, git_gate, home, inbox, master_lock, processes, running

CHAIN_JOBS = 4
# A report goes on only when it says that it asks nothing: the line `QUESTIONS: none`, marked up or not, and no other question line.
_NONE_LINE = re.compile(r"(?i)(?:[-+*]|\d+[.)])?[ \t#*_`]*questions[*_`]*:[ \t*_`]*none[ \t*_`.]*")
# The master's mark for a question of a report that it has decided: it stands for `none` and outweighs the other question lines.
_DECIDED_LINE = re.compile(r"(?i)(?:[-+*]|\d+[.)])?[ \t#*_`]*questions[*_`]*:[ \t*_`]*decided\b.*")
_QUESTION_LINE = re.compile(r"(?i)[\W\d_]*(?:open[ \t]+)?questions?(?![^\W_]|[-._][^\W_])")	# the first word of a line
def chain_plan(job, then, group=None):
	"""Check the chain and group options of a launcher before anything starts. THEN: [(job, brief file, kind)]."""
	batching.check_group(group)
	if not then:
		return None
	if len(then) >= CHAIN_JOBS:
		raise ValueError("a chain has at most %d jobs" % CHAIN_JOBS)
	names = [job] + [step[0] for step in then]
	if len(set(names)) != len(names):
		raise ValueError("every job of a chain needs its own name")
	lock = master_lock.live_lock()
	if not lock:
		raise ValueError("a chain needs a live master lock")
	if lock.get("pid") != processes.session_pid() or any(os.environ.get(k) for k in git_gate.AGENT_ENV):
		raise ValueError("only the master session starts a chain")
	return {"fence": lock.get("fence_token"), "since": batching.newest()}


def _decided(text):
	"""True when a line of the report TEXT is `QUESTIONS: decided`."""
	return any(_DECIDED_LINE.fullmatch(line.strip()) for line in text.split("\n"))


def _nothing_asked(text, require_none=True):
	"""Reject open question lines. A report also needs an explicit `QUESTIONS: none`."""
	found = not require_none
	for line in text.split("\n"):
		line = line.strip()
		if _NONE_LINE.fullmatch(line):
			found = True
		elif _QUESTION_LINE.match(line):
			return False
	return found


def job_result(job, rc, since):
	"""-> (ended well, one report line) of the ended JOB; SINCE: the newest inbox number when it was started."""
	try:
		entry = next((e for e in reversed(running.read_procs()) if e.get("kind") == "agent" and e.get("agent") == job), {})
		path = entry.get("status") and status_files.status_abspath(entry)
		status = path and PC.latest_agent_status(path, decorated=True)
		why = ""
		if rc:
			why = "exit %s" % rc
		elif not (status and re.match(r"STATUS: DONE\b", status)) and not (entry.get("job_kind") == "sweep" and not status):
			why = "no STATUS: DONE"
		reports = [os.path.join(entry["work_dir"], n) for n in ("report.md", "final.md")] if entry.get("work_dir") else []
		reports = [r for r in reports if os.path.isfile(r)]
		texts = []
		for report in reports:
			with open(report, encoding="utf-8", errors="replace") as f:
				texts.append(f.read())
		silent = any(_decided(t) for t in texts) or bool(texts) and all(_nothing_asked(t) for t in texts)
		if not why and not silent:
			why = "no line `QUESTIONS: none` in the report"
		if not why and any(p["inbox_id"] > since and p.get("from") == job for p in inbox.read_inbox(wait=2)[0]):
			why = "the job posted to the master"
		line = "%s: %s" % (job, status or "exit %s, no status line" % rc)
		if why:
			line += " [%s]" % why
		if reports:
			line += " (report %s)" % reports[0]
		return not why, line
	except Exception as ex:
		return False, "%s: exit %s, result not readable: %s" % (job, rc, ex)


def chain_blocked(plan, provider, kind, root):
	"""Why the next job of the chain must not start, else None. An error is a reason too."""
	try:
		lock = master_lock.live_lock()
		if not lock or lock.get("fence_token") != plan["fence"]:
			return "the master lock is no longer held by the session that started the chain"
		full = disk_guard.agent_start(home.PROJECT_RECORD, root)
		if full:
			return full
		from smk.usage import provider_quota
		ok, why = for_master(provider_quota, submod).provider_usable(provider, home.STATE, home.CONFIG, master_provider=lock.get("provider"), kind=kind)
		return None if ok else why or "the provider cannot be used"
	except Exception as ex:
		return "the start checks failed: %s" % ex


def run_chain(plan, job, rc, then, check, start):
	"""After the first JOB of a chain ended with RC: start the jobs of THEN one by one while each ends well. CHECK(step) raises
	or returns why it cannot start; START(step) runs it and returns its exit code. A stop request passes through.
	-> (exit code, ended well, report lines)."""
	ok, line = job_result(job, rc, plan["since"])
	lines = [line]
	for step in then:
		reason, go = "the chain ended at the job before", False
		if ok:
			since = batching.newest()
			try:
				reason = check(step)
				go = reason is None	# the only way to a start: the checks ran to their end and named nothing
			except PC.StopRequested:
				raise
			except Exception as ex:
				reason = str(ex) or type(ex).__name__
			if go:
				try:
					rc = start(step)
					ok, line = job_result(step[0], rc, since)
				except PC.StopRequested:
					raise
				except Exception as ex:
					rc, ok, line = rc or 1, False, "%s: failed: %s" % (step[0], ex)
				lines.append(line)
				continue
			ok = False
		lines.append("%s: not started: %s" % (step[0], reason or "refused without a reason"))
	return rc, ok, lines
