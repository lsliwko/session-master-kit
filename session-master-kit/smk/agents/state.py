"""One read-only decision about an agent attempt for CLI, dashboard, supervision and task progress."""
import math
import os
import re
import time

from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.session import observations

LIVE = ("RUNNING", "WAITING", "FINISHING")
RESERVED = LIVE + ("UNKNOWN", "REGISTERED")
FINAL = ("DONE", "FAILED", "PARTIAL", "BLOCKED", "CANCELLED", "STOPPED")


def continued_by_name(entry, other, names):
	"""True when the later agent OTHER of a shared task has the job name of ENTRY plus 1-2 digits or one letter (letter only after a
	digit), or the next number of a chain whose first job is in NAMES. It names no `continues`, but it continues the job. One that was
	registered while the worker of ENTRY still ran is a job beside it."""
	if not set(entry.get("tasks") or ()) & set(other.get("tasks") or ()) or not str(other.get("added") or "") >= str(entry.get("added") or "~"):
		return False
	ended, began = entry.get("worker_exit"), timefmt.parse_local(other.get("added"))
	if type(ended) not in (int, float):	# the launcher writes seconds, older records hold a text
		ended = timefmt.parse_local(ended)
	if ended and began and began < ended - 60:
		return False
	name, later = (re.sub(r"-20\d{6}$", "", str(e.get("agent") or "")) for e in (entry, other))
	if not name or name == later:
		return False
	suffix = later[len(name):] if later.startswith(name) else ""
	if re.fullmatch(r"[b-z]" if name[-1].isdigit() else r"\d{1,2}|[b-z]", suffix):
		return True
	mine, theirs = (re.fullmatch(r"(.*?[^\d])(\d{1,2})", n) for n in (name, later))
	return bool(mine and theirs and mine[1] == theirs[1] and int(theirs[2]) > int(mine[2]) and mine[1] in names)


def may_run(entry):
	"""False when the registry entry alone rules out a RESERVED state: archived, or done with no worker left to check.
	resolve() gives such an entry no RESERVED state whatever its status file says, so a caller that wants only those skips the read."""
	return not entry.get("archived") and not (entry.get("done") and (not entry.get("worker_pid") or entry.get("worker_exit")))


def resolve(entry, project, root=None, line=None, now=None, probe=None, locate=None):
	"""Separate observed execution from the reported result and the owner's session. LOCATE(entry) names the status file (default: below PROJECT)."""
	now = time.time() if now is None else now
	if probe is None:
		from smk.session.identity import identity_state
		probe = lambda row: identity_state(row.get("pid"), row.get("lstart"))
	if line is None and not entry.get("archived"):	# an archived attempt is settled without its status file
		path = entry.get("status")
		line = PC.latest_agent_status(locate(entry) if locate else os.path.join(project, path), decorated=True) if isinstance(path, str) and path else None
	line = line or entry.get("final") or ""
	match = re.match(r"^STATUS:\s*(\w+)\b", line, re.I)
	report = match[1].upper() if match else entry.get("outcome")
	exited = entry.get("worker_exit")
	worker = entry.get("worker_pid")
	start = entry.get("worker_lstart")
	drift = []
	facts = dict(line=line, drift=drift)

	def result(state, source, reason=""):
		"""Keep the proof and the classification together."""
		return dict(facts, state=state, active=state in LIVE, source=source, reason=reason)

	if entry.get("archived"):
		return result("ARCHIVED", "registry")
	if worker and not exited:
		identity = probe(dict(pid=worker, lstart=start, role="agent-worker")) if type(worker) is int and worker > 1 else "unknown"
		if identity == "alive" and isinstance(start, str) and start.strip() not in ("", "0"):
			beat = observations.read(root, entry, "beat")
			if beat and isinstance(beat.get("at"), (float, int)) and math.isfinite(beat["at"]) and beat.get("worker_pid") == worker:
				if beat["at"] - now > 60:	# a heartbeat from the future proves nothing about the worker
					drift.append("future-heartbeat")
				else:
					facts["heartbeat_age"] = max(0, int(now - beat["at"]))
					if facts["heartbeat_age"] >= 60:
						drift.append("stale-heartbeat")
			elif entry.get("agent_run"):
				drift.append("missing-heartbeat")
			if entry.get("done") or report in FINAL + ("HANDOFF",):
				return result("FINISHING", "worker", line)
			wait = observations.read(root, entry, "wait")
			if wait.get("resource") and isinstance(wait.get("at"), (float, int)) and 0 <= now - wait["at"] < 60:
				facts["wait"] = wait
				return result("WAITING", "worker", str(wait["resource"]))
			if report == "WAITING":	# the agent's own `STATUS: WAITING <what>` line, until its next STATUS line
				return result("WAITING", "status", line)
			return result("RUNNING", "worker")
		if identity != "dead":
			drift.append("worker-unverified")
			return result("UNKNOWN", "worker", "Cannot verify worker identity")
		if not entry.get("done"):
			drift.append("missing-exit")
	if report == "STOPPED":
		return result(report, "status", line)
	if entry.get("worker_rc") and report not in ("FAILED", "PARTIAL", "CANCELLED", "BLOCKED", "HANDOFF"):
		if report == "DONE":
			drift.append("exit-conflict")
		return result("FAILED", "exit", "Worker exit %s" % entry["worker_rc"])
	if report in FINAL + ("HANDOFF",):
		return result(report, "status", line)
	if entry.get("done"):
		ended = timefmt.parse_local(entry.get("ended"))
		if not entry.get("outcome") and not entry.get("result") and (ended is None or now - ended <= 86400):	# an old one stays as it is
			drift.append("missing-outcome")
		return result("DONE", "registry", "No final status")
	if exited or worker:
		return result("STOPPED", "exit" if exited else "worker", "No final status")
	if entry.get("orphaned"):
		return result("ORPHANED", "registry")
	if entry.get("ended"):
		return result("STOPPED", "registry")
	if entry.get("idle") or report in ("IDLE", "PAUSED"):
		return result(report if report in ("IDLE", "PAUSED") else "IDLE", "registry")
	if entry.get("launcher_pid"):
		if probe(dict(pid=entry["launcher_pid"], lstart=entry.get("launcher_lstart"))) == "dead":
			drift.append("missing-worker")
			return result("STOPPED", "launcher")
		return result("REGISTERED", "launcher", "Awaiting worker")
	if entry.get("pid") and probe(entry) == "dead":
		return result("ORPHANED", "owner")
	if "registered by master.py brief" in str(entry.get("what")) and not entry.get("agent_id"):
		return result("REGISTERED", "brief", "Awaiting worker")
	drift.append("unverified")
	return result("UNKNOWN", "registration", "No verified worker")


def reconcile(entries, rows, titles, now, fence):
	"""Compare measured execution and stored task disposition without changing either store."""
	from smk.agents.status_files import entry_key
	drift = []
	live = set()
	for entry, facts in entries:
		if facts["state"] == "ARCHIVED":
			continue
		job = entry.get("agent")
		tasks = entry.get("tasks") or []
		settled = entry.get("done") and tasks and all(titles.get(t, {}).get("open") is False for t in tasks)
		for reason in facts["drift"]:
			if reason == "worker-unverified" and settled:
				continue
			drift.append(dict(agent=job, reason=reason))
		if not facts["active"]:
			continue
		if not tasks:
			drift.append(dict(agent=job, reason="unassigned"))
		for tid in tasks:
			meta = titles.get(tid, {})
			if not meta.get("open") or meta.get("project_id", "home") != entry_key(entry):
				drift.append(dict(agent=job, task=tid, reason="closed-or-unmatched"))
			elif meta.get("ledger_status", "").lower().startswith(("paused", "blocked", "hold", "waiting", "done")):
				waits = [w.strip() for w in str(meta.get("after") or "").split(",")]
				if meta["ledger_status"].lower().startswith(("blocked", "waiting")) and "agent %s" % job in waits:
					live.add(tid)	# the task waits for this very agent: the normal way, no difference
					continue
				drift.append(dict(agent=job, task=tid, reason="held-with-worker"))
			live.add(tid)
	for row in rows:
		tid = row["task_id"]
		if row.get("state") == "in_progress" and tid not in live:
			reason = "closed-task" if titles.get(tid, {}).get("open") is False else "no-verified-worker"
			drift.append(dict(task=tid, reason=reason))
	return dict(verified_at=now, fence=fence, drift=drift)
