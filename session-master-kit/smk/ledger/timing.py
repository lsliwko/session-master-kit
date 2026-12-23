"""Time a task was open and active: spans, merged agent intervals, status-file activity."""
import os
import re
import time
from smk.base import facts_cache
from smk.base import timefmt
from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import format
open = PC.text_open  # text files are UTF-8 on every OS


def task_spans(events):
	"""{task number: {"start", "end" (None while open), "since" (date)}} from add/done/reopen events of kind "t". Real timestamps
	(`ts`) for live events, the recorded dates for imported ones."""
	sp = {}
	for ev in events:
		if ev.get("kind") != "t":
			continue
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		if e == "add" and n not in sp:
			t = None if ev.get("imported") else format._epoch(ev.get("ts"))
			t = t if t is not None else format._epoch(ev.get("added") or str(ev.get("ts", ""))[:10])
			if t is not None:
				sp[n] = {"start": t, "end": None, "since": timefmt.format_local(t, "%Y-%m-%d")}
		elif n in sp and e == "done":
			t = None if ev.get("imported") else format._epoch(ev.get("ts"))
			sp[n]["end"] = t if t is not None else format._epoch(ev.get("date") or str(ev.get("ts", ""))[:10])
		elif n in sp and e == "reopen":
			sp[n]["end"] = None
	return sp


def span_text(sp, view=False, now=None):
	"""'open 1d4h' (open -> done, or open so far), 'open since YYYY-MM-DD' (view of an open task: no text that changes by itself)."""
	if not sp:
		return ""
	if sp.get("end") is not None:
		return "open " + format.fmt_dur(sp["end"] - sp["start"])
	return ("open since " + sp["since"]) if view else ("open " + format.fmt_dur((now or time.time()) - sp["start"]))


def tokens_note(s, span=""):
	"""'1.2M, agent time: 2h10m (3 agents, 1 manual), open 1d4h; models: claude-opus-5-5 1.1M, ? 100k' from one task_token_summary
	entry (the models part only when an event names a model; '?' = events without one)."""
	ag, man = s["agents"], s["manual"]
	parts = ([f"{len(ag)} agent{'s' if len(ag) != 1 else ''}"] if ag else []) + ([f"{man} manual"] if man else [])
	atime = ", agent time: " + format.fmt_dur(s["seconds"]) if s["seconds"] else ""
	if s.get("elapsed") and s.get("active") is not None and s["active"] < s["elapsed"]:
		atime += f" [elapsed {format.fmt_dur(s['elapsed'])}, active {format.fmt_dur(s['active'])}]"	# union of overlapping agents; idle gaps removed
	miss = s.get("tokens_missing") or 0	# summaries without the counters (older shape) count as complete
	if miss and not s.get("tokens_known"):
		head = "tokens unknown" + atime
	elif miss:
		head = f"{s['tokens']:,} measured, partial ({miss} record{'s' if miss != 1 else ''} without count)" + atime
	else:
		head = format.fmt_tokens(s["tokens"]) + atime
	models = s.get("models") or {}
	mtxt = ("; models: " + ", ".join(f"{m} {format.fmt_tokens(t)}" for m, t in sorted(models.items(), key=lambda kv: (-kv[1], kv[0])))
	        if any(m != "?" for m in models) else "")
	return f"{head} ({', '.join(parts)})" + (", " + span if span else "") + mtxt


IDLE_GAP_SECONDS = 600	# 10.7.2: a gap without activity longer than this is idle (not active) time


def merge_intervals(iv):
	"""Union of [start, end] epoch pairs (overlapping agents are counted once)."""
	out = []
	for a, b in sorted(x for x in iv if x[1] > x[0]):
		if out and a <= out[-1][1]:
			out[-1][1] = max(out[-1][1], b)
		else:
			out.append([a, b])
	return out


def active_seconds(interval, activity, idle=IDLE_GAP_SECONDS):
	"""Active seconds of one [start, end] interval: gaps between consecutive activity points (start, end included) longer than IDLE
	are dropped. None when no activity point lies inside (nothing to measure from; never estimated)."""
	a, b = interval
	pts = sorted(t for t in activity if a < t < b)
	if not pts:
		return None
	pts = [a] + pts + [b]
	return int(sum(y - x for x, y in zip(pts, pts[1:]) if y - x <= idle))


def status_index():
	"""Index the registry once, newest status path first for each agent name and ID."""
	paths, named = {}, {}
	repo = host.scoped("REPO")	# a request about another installation: its files, not those of the projects of this one
	try:
		for e in reversed(host.up("read_procs")()):
			if e.get("kind") != "agent" or not isinstance(e.get("status"), str) or not e["status"]:
				continue
			p = os.path.join(repo, e["status"]) if repo else host.up("status_abspath")(e)
			folder = dict(_folders(repo)).get(None if repo else host.up("entry_key")(e))
			for key in (e.get("agent"), e.get("agent_id")):
				if isinstance(key, str):
					entries = paths.setdefault(key, [])
					if p not in entries:
						entries.append(p)
					if folder:	# also by its name, but only in its own project
						named.setdefault(key, []).append(os.path.join(folder, key + ".md"))
	except Exception:
		pass
	return {key: entries + [p for p in dict.fromkeys(named.get(key, ())) if p not in entries] for key, entries in paths.items()}


def _folders(repo):
	"""[(project key, status folder)] of all projects, for the installation REPO its own one."""
	return [(None, os.path.join(repo, host.up("TOOLING").get("status_dir", "docs/agent-status")))] if repo else host.up("status_dirs")()


def status_activity(agent, lookup=status_index):
	"""Epoch times of the '- YYYY-MM-DD HH:MM' milestone lines in the agent's status file (best effort, [] when missing).
	10.8.1: the status file registered for the agent (procs.json "status", e.g. docs/agent-status/<job>-YYYYMMDD.md) first, then
	<status folder of its project>/<agent>.md; without an entry the one project that has such a file. A file is parsed again only when its inode, size or modification time changed."""
	for path in _status_paths(agent, lookup):
		try:
			s = os.stat(path)
			key = (s.st_ino, s.st_size, s.st_mtime_ns)
			hit = _ACTIVITY.get(path)
			if hit is None or hit[0] != key:
				hit = _ACTIVITY[path] = (key, facts_cache.fact("milestones", path, s, lambda: _milestones(path), list))
			return list(hit[1])
		except Exception:
			continue
	return []


def _milestones(path):
	"""Epoch times of the milestone lines of the status file PATH."""
	with open(path) as f:
		return [t for t in (format._epoch(m.group(1)) for m in re.finditer(r"^- (\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?)", f.read(), re.M)) if t]


_ACTIVITY = {}	# status file path -> ((inode, size, mtime_ns), milestone epochs)


_STATUS_PATHS = {}


def _status_paths(agent, lookup=status_index):
	"""Candidate status files of AGENT (registry lookups cached for 60 s per agent name)."""
	key = str(agent)
	hit = _STATUS_PATHS.get(key)
	if hit and time.time() - hit[0] < 60:
		return hit[1]
	out = list(lookup().get(key, ()))
	if not out:
		out = [os.path.join(folder, key + ".md") for _, folder in _folders(host.scoped("REPO"))]
		out = out if sum(map(os.path.isfile, out)) < 2 else []
	_STATUS_PATHS[key] = (time.time(), out)
	return out
