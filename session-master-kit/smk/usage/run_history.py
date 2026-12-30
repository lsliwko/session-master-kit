"""Project-local histories of hook refusals and test packs."""
from datetime import datetime, timezone
import os
import re
import sys

REFUSALS = "command-refusals.json"
REFUSAL_COUNTS = "refusal-counts.json"	# refusals per UTC day, project, tool and gate
TEST_PACKS = "test-pack-timings.json"
HISTORY_LIMIT = 250


def utc_now():
	"""Return the current UTC timestamp in ISO format."""
	return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rows(files, path):
	"""Return readable object rows from a bounded history file."""
	return [r for r in files.read_json(path, default=[], kind=list) if isinstance(r, dict)]


def _append(files, path, rows, hook=False):
	"""Merge bounded history under the state file lock."""
	def merge(previous):
		"""Retain the newest rows, independent of the write order."""
		from smk.base import local_rows
		fresh = [local_rows.new(REFUSALS, r) for r in rows] if os.path.basename(path) == REFUSALS else rows
		result = [r for r in previous if isinstance(r, dict)] + fresh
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


def record_pack(PC, state, name, started, duration, counts, project_id="home"):
	"""Record a completed pack and its result from either launcher."""
	ci = os.environ.get("CI", "").lower() in ("1", "true") or os.environ.get("GITHUB_ACTIONS") == "true"
	platform = PC.platform_name()
	row = {"time": started, "project_id": project_id, "source": "ci_pack" if ci else "local_pack", "name": name, "duration_s": round(duration, 3),
	       "platform": os.environ.get("RUNNER_OS", platform) if ci else platform,
	       "python": ".".join(map(str, sys.version_info[:3])), "result": "failed" if counts["FAIL"] else "passed",
	       "counts": {key.lower(): counts[key] for key in ("PASS", "FAIL", "SKIP")}}
	_append(PC.state_files(), os.path.join(state, TEST_PACKS), [row])
