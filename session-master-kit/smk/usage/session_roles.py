"""Role of a recorded session: master, sub-agent, or unknown. Read by the context tuning, which learns each role separately.

A ledger row (session-stats.jsonl) is an AGENT when its kind is `agent...` or when its session id is registered for a sub-agent process
(procs.json, agent-runs.jsonl, codex-runs.jsonl). It is a MASTER when its session id holds the master lock, was recorded as master in
compactions.jsonl, or is the parent of an agent row. Every other session is unknown: it counts for no role and is only reported.
The agent registry wins, because a sub-agent can start sub-agents of its own.
"""
import os
import re

from smk.base import platform_compat as PC

RUN_FILES = ("agent-runs.jsonl", "codex-runs.jsonl")
RESEARCH_REASONS = ("research limit", "model maximum")	# context_limit reasons of a deep-research job (providers.parse_context_limit)

_FILE_PREFIX = re.compile(r"^rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-")


def session_key(sid):
	"""Return the bare session id: the ledger keeps a Codex session under its file name, the run files and the lock under the thread id."""
	return _FILE_PREFIX.sub("", str(sid or ""))


def role_index(state, rows, observations=None):
	"""Return {"agents": {session id: context limit reason or ""}, "masters": {session id}} from the state files in STATE and the ledger ROWS."""
	sf = PC.state_files()
	agents, masters = {}, set()
	for name in RUN_FILES:
		for r in sf.read_rows(os.path.join(state, name)):
			if observations is not None:
				observations.append((r, r.get("kind")))
			if r.get("session"):
				agents.setdefault(session_key(r["session"]), "")
	for p in sf.read_json(os.path.join(state, "procs.json"), [], kind=list):
		if isinstance(p, dict) and p.get("kind") == "agent":
			if observations is not None:
				observations.append((p, p.get("job_kind")))
			limit = p.get("context_limit")
			reason = str(limit.get("reason") or "") if isinstance(limit, dict) else ""
			for key in ("agent_id", "session_id", "session"):
				if p.get(key):
					sid = session_key(p[key])
					agents[sid] = reason or agents.get(sid, "")
	lock = sf.read_json(os.path.join(state, "master.json"), {}, kind=dict)
	if lock.get("session_id"):
		masters.add(session_key(lock["session_id"]))
	for r in sf.read_rows(os.path.join(state, "compactions.jsonl")):
		if r.get("master") is True and r.get("session_id"):
			masters.add(session_key(r["session_id"]))
	for r in rows:
		if isinstance(r, dict) and str(r.get("kind") or "").startswith("agent") and r.get("session"):
			masters.add(session_key(r["session"]))
	return {"agents": agents, "masters": masters}


def run_role(sid, index):
	"""Return "master", "agent" or "unknown" for the session id SID alone."""
	key = session_key(sid)
	if key in index["agents"]:
		return "agent"
	return "master" if key in index["masters"] else "unknown"


def usage_index(state, rows, observations=None):
	"""role_index() plus the sessions of the older masters that the master lock still lists."""
	index = role_index(state, rows, observations)
	lock = PC.state_files().read_json(os.path.join(state, "master.json"), {}, kind=dict)
	previous = lock.get("previous")
	for p in previous if isinstance(previous, list) else []:
		if isinstance(p, dict) and p.get("session_id"):
			index["masters"].add(session_key(p["session_id"]))
	return index


def session_role(row, index):
	"""Return "master", "agent" or "unknown" for the ledger ROW, or "" for a row that is no session (approval reviews, archive rollups)."""
	kind = str(row.get("kind") or "")
	if kind.startswith("agent"):
		return "agent"
	if kind != "session":
		return ""
	sid = session_key(row.get("session"))
	return run_role(sid, index)


def is_research(row, index, tier):
	"""True for a deep-research session: a model of the deep TIER, or a job that was given the research limit or the model maximum."""
	ids = (row.get("session") if row.get("kind") == "session" else None, row.get("agent_id"))
	return tier == "deep" or any(index["agents"].get(session_key(i), "").startswith(RESEARCH_REASONS) for i in ids if i)
