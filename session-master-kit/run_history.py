"""Project-local histories of hook refusals, test packs and imported CI job timings."""
from datetime import datetime, timezone
import json
import os
import re
import sys
from smk.base.errors import KitError

REFUSALS = "command-refusals.json"
REFUSAL_COUNTS = "refusal-counts.json"	# refusals per UTC day, project, tool and gate
TEST_PACKS = "test-pack-timings.json"
CI_JOBS = "ci-job-timings.json"
HISTORY_LIMIT = 250


def utc_now():
	"""Return the current UTC timestamp in ISO format."""
	return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rows(files, path):
	"""Return readable object rows from a bounded history file."""
	return [r for r in files.read_json(path, default=[], kind=list) if isinstance(r, dict)]


def _append(files, path, rows, key=None, hook=False):
	"""Merge bounded history under the state file lock, deduplicating by KEY when supplied."""
	def merge(previous):
		"""Retain the newest rows, independent of the import or write order."""
		result = [r for r in previous if isinstance(r, dict)] + rows
		if key:
			result = list({(r.get("project_id", "home"), str(r.get(key))): r for r in result if r.get(key) is not None}.values())
		return sorted(result, key=lambda r: str(r.get("time", "")))[-HISTORY_LIMIT:]

	files.update_json(path, merge, default=[], hook=hook, separators=(",", ":"))


def _agents(files, state):
	"""Resolve provider IDs against the current process registry, including completed runs."""
	return {r["agent_id"]: r["agent"] for r in _rows(files, os.path.join(state, "procs.json"))
	        if r.get("kind") == "agent" and isinstance(r.get("agent_id"), str) and isinstance(r.get("agent"), str)}


def _tool_label(data):
	"""Return a tool or executable name without paths, arguments or environment assignments."""
	tool = data.get("tool_name")
	if tool != "Bash":
		return tool if isinstance(tool, str) and re.fullmatch(r"[\w.-]{1,80}", tool) else "Tool"
	cmd = (data.get("tool_input") or {}).get("command")
	if isinstance(cmd, str):
		start = re.sub(r"^(?:\s*\w+=(?:\"[^\"]*\"|'[^']*'|[^\s;|&]+)\s+)+", "", cmd[:1024])
		token = re.match(r'''\s*(?:"([^"]+)"|'([^']+)'|([^\s;&|<>]+))''', start)
		if token:
			name = re.split(r"[/\\]", next(x for x in token.groups() if x is not None))[-1]
			if re.fullmatch(r"[\w.-]{1,80}", name):
				return name
	return "Shell command"


def _count(files, state, row):
	"""Count ROW in the daily refusal counter: the history keeps only HISTORY_LIMIT rows, the counter every refusal of a day."""
	def add(days):
		"""One more for the day, project, tool and gate of ROW; days older than a month go."""
		key = "%s|%s|%s" % (row["project_id"], row["tool"], row["gate"])
		day = days.setdefault(row["time"][:10], {})
		day[key] = day.get(key, 0) + 1
		return {d: days[d] for d in sorted(days)[-31:]}

	files.update_json(os.path.join(state, REFUSAL_COUNTS), add, default={}, hook=True, separators=(",", ":"))


def record_refusal(P, state, data, gate):
	"""Record a kit hook refusal without changing the hook decision if logging fails."""
	try:
		files = P.PC.state_files()
		agents = _agents(files, state)
		raw_id = data.get("session_id")
		session = raw_id if isinstance(raw_id, str) else ""
		path = data.get("transcript_path")
		agent_id = (P.hook_agent_id(data) or P.transcript_agent_id(path if isinstance(path, str) else "")
		            or (session if session in agents else ""))
		row = {"time": utc_now(), "project_id": data.get("project_id", "home"), "tool": _tool_label(data), "gate": gate, "agent_id": agent_id,
		       "agent": agents.get(agent_id, "")}
		_append(files, os.path.join(state, REFUSALS), [row], hook=True)
		_count(files, state, row)
	except Exception:
		pass


def refusal_groups(files, state, project_id=None):
	"""Return newest-first refusals grouped by registered job or provider agent ID."""
	agents = _agents(files, state)
	groups = {}
	for row in reversed(_rows(files, os.path.join(state, REFUSALS))):
		owner = row.get("project_id", "home")
		if project_id and project_id != owner:
			continue
		aid = row.get("agent_id") or ""
		if not isinstance(aid, str):
			continue
		name = row.get("agent") or agents.get(aid) or ""
		key = (owner, "job", name) if name else (owner, "id", aid)
		label = name or ("Agent " + aid if aid else "Session without an agent ID")
		group = groups.setdefault(key, {"project_id": owner, "agent": label, "events": []})
		group["events"].append({k: row.get(k, "") for k in ("time", "tool", "gate")})
	return list(groups.values())


def record_pack(PC, state, name, started, duration, counts, project_id="home"):
	"""Record a completed pack and its result from either launcher."""
	ci = os.environ.get("CI", "").lower() in ("1", "true") or os.environ.get("GITHUB_ACTIONS") == "true"
	platform = PC.platform_name()
	row = {"time": started, "project_id": project_id, "source": "ci_pack" if ci else "local_pack", "name": name, "duration_s": round(duration, 3),
	       "platform": os.environ.get("RUNNER_OS", platform) if ci else platform,
	       "python": ".".join(map(str, sys.version_info[:3])), "result": "failed" if counts["FAIL"] else "passed",
	       "counts": {key.lower(): counts[key] for key in ("PASS", "FAIL", "SKIP")}}
	_append(PC.state_files(), os.path.join(state, TEST_PACKS), [row])


def _ci_rows(document):
	"""Convert completed GitHub Actions jobs into timings, ignoring jobs without a measured span."""
	jobs = document.get("jobs") if isinstance(document, dict) else None
	if not isinstance(jobs, list):
		raise ValueError("Expected a GitHub Actions jobs response with a jobs array.")
	for job in jobs:
		if not isinstance(job, dict) or job.get("status") != "completed" or type(job.get("id")) is not int:
			continue
		try:
			start, end = (datetime.fromisoformat(job[field].replace("Z", "+00:00"))
			              for field in ("started_at", "completed_at"))
			if start.tzinfo is None or end.tzinfo is None or end < start:
				continue
		except (AttributeError, KeyError, ValueError):
			continue
		yield {"id": job["id"], "time": start.astimezone(timezone.utc).isoformat(timespec="seconds"),
		       "source": "ci_job", "name": str(job.get("name") or "Job")[:180],
		       "workflow": str(job.get("workflow_name") or "")[:120], "run_id": job.get("run_id"),
		       "duration_s": (end - start).total_seconds(), "result": str(job.get("conclusion") or "")[:40]}


def timings(files, state, project_id=None):
	"""Return newest-first test pack and CI job timings for the dashboard."""
	rows = _rows(files, os.path.join(state, TEST_PACKS)) + _rows(files, os.path.join(state, CI_JOBS))
	for row in rows:
		row.setdefault("project_id", "home")
	if project_id:
		rows = [row for row in rows if row["project_id"] == project_id]
	return sorted(rows, key=lambda r: str(r.get("time", "")), reverse=True)


def import_ci(args):
	"""Import job timing exports from local files without contacting the CI server."""
	if not args or any(arg.startswith("-") for arg in args):
		raise KitError("usage: master.py ci-timings-import JOBS.json [JOBS.json ...]")
	try:
		rows = []
		for path in args:
			with open(path, encoding="utf-8-sig") as f:
				rows.extend(_ci_rows(json.load(f)))
		if rows:
			for row in rows:
				row["project_id"] = M.PROJECTS.current() if M.PROJECTS else "home"
			_append(M.PC.state_files(), os.path.join(M.STATE, CI_JOBS), rows, key="id")
	except (OSError, ValueError) as ex:
		raise KitError(str(ex))
	print(f"CI timing records imported: {len({r['id'] for r in rows})}")
