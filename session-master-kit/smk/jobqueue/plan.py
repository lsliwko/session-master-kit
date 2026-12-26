"""Which waiting job starts where. No files, no processes: the queue state, the machine settings and the last looks go in."""
import time


def order(job):
	"""Highest priority first, then first come."""
	return -job["priority"], job.get("rank", job["id"]), job["id"]


def _two(value):
	"""A measured number as the view and the reasons both give it: two decimals, rounded here only."""
	return None if value is None else round(value, 2)


def machines(runners, state, seen, cfg, now=None):
	"""The machine rows of the view from the settings, the last looks and the jobs that hold room."""
	now = now or time.time()
	rows = []
	for r in runners:
		look = seen.get(r["name"]) or {}
		held = [j for j in state["jobs"] if j["state"] in ("copying", "running") and j["machine"] == r["name"]]
		cpus = r.get("cpus") or look.get("cpus") or 1
		row = {"name": r["name"], "label": r.get("label") or r["name"], "kind": "ssh" if r.get("ssh") else "local",
		       "tags": sorted(set(r.get("tags") or ()) | ({look["os"]} if look.get("os") else set())), "cpus": cpus,
		       "load1": _two(look.get("load1")), "max_load": r.get("max_load", cpus), "mem_total_gb": look.get("mem_total_gb"),
		       "mem_free_gb": _two(look.get("mem_free_gb")), "disk_free_gb": look.get("disk_free_gb"), "min_disk_gb": r.get("min_disk_gb", 5),
		       "slots": r.get("slots", 1), "slots_used": len(held), "last_resort": bool(r.get("last_resort")),
		       "running": [j["id"] for j in held], "last_seen": look.get("last_seen"), "_runner": r, "_held": held, "_look": look}
		# the load average and the free memory lag behind a start
		fresh = [j for j in held if now - (j.get("started_ts") or now) < cfg["fresh_seconds"]]
		load = (look.get("load1") or 0) + sum(j["cpus"] for j in fresh)
		mem = look.get("mem_free_gb")
		mem = None if mem is None else mem - sum(j["mem_gb"] for j in fresh)
		row["_mem"] = mem
		if r["name"] in (state.get("paused_machines") or ()):
			row["state"], row["reason"] = "paused", "paused by hand"
		elif not look.get("ok"):
			row["state"], row["reason"] = "offline", look.get("error") or "not looked at yet"
		elif look.get("quiet"):
			row["state"], row["reason"] = "busy", "a quiet heavy run holds this machine"
		elif row["slots_used"] >= row["slots"]:
			row["state"], row["reason"] = "busy", "all %d places are taken" % row["slots"]
		else:
			over = []
			if look.get("load1", 0) is None:
				over.append("the load cannot be read")
			elif load >= row["max_load"]:
				over.append("load %.2f, limit %g" % (load, row["max_load"]))
			if mem is not None and mem < r.get("min_mem_gb", 1):
				over.append("%.2f GB memory free, at least %g" % (mem, r.get("min_mem_gb", 1)))
			if look.get("disk_free_gb") is not None and look["disk_free_gb"] < row["min_disk_gb"]:
				over.append("%.0f GB disk free, at least %g" % (look["disk_free_gb"], row["min_disk_gb"]))
			if r.get("needs_power") and look.get("power") is False:
				over.append("runs on battery")
			row["state"], row["reason"] = ("over_limit", "; ".join(over)) if over else ("online", "free")
		rows.append(row)
	return rows


def why_never(job, m):
	"""Why the machine M may never run JOB, or None."""
	r = m["_runner"]
	if job["only"] and m["name"] not in job["only"]:
		return "not named by --only"
	if m["name"] in job["not"]:
		return "excluded by --not"
	# the system tag comes with the first look: a machine never looked at is not refused for it
	known = set(m["tags"]) | (set() if m["_look"].get("os") else {"linux", "macos", "windows"})
	missing = sorted(set(job["needs"]) - known)
	if missing:
		return "has no " + ", ".join(missing)
	if r.get("only_kinds") and job["kind"] not in r["only_kinds"]:
		return "takes only jobs of kind " + ", ".join(r["only_kinds"])
	if job["kind"] and job["kind"] in (r.get("never_kinds") or ()):
		return "takes no jobs of kind " + job["kind"]
	if (r.get("cpus") or m["_look"].get("cpus")) and job["cpus"] > m["cpus"]:
		return "has %d processors, the job needs %d" % (m["cpus"], job["cpus"])
	if m["mem_total_gb"] and job["mem_gb"] > m["mem_total_gb"]:
		return "has %.1f GB memory, the job needs %g" % (m["mem_total_gb"], job["mem_gb"])
	return None


def refused(job, rows):
	return {m["name"]: why for m in rows for why in [why_never(job, m)] if why}


def _no_room(job, m):
	"""Why JOB cannot start on M now, or None."""
	if m["state"] != "online":
		return m["reason"]
	if sum(j["cpus"] for j in m["_held"]) + job["cpus"] > m["cpus"]:
		return "processors are taken"
	if m["_mem"] is not None and m["_mem"] - job["mem_gb"] < m["_runner"].get("min_mem_gb", 1):
		return "not enough free memory"
	return None


def plan(state, rows, cfg, now=None):
	"""{"start": [(job id, machine)], "cancel": {job id: why}, "why": {job id: text}}; at most one start per machine and look."""
	now = now or time.time()
	out = {"start": [], "cancel": {}, "why": {}}
	states = {j["id"]: j["state"] for j in state["jobs"]}
	taken, held_for = set(), {}
	for job in sorted((j for j in state["jobs"] if j["state"] == "waiting" and "start" not in j), key=order):	# agent rows: starts.py
		number = job["id"]
		bad = [n for n in job["after"] if states.get(n) in ("failed", "cancelled")]
		if bad:
			out["cancel"][number] = out["why"][number] = "job %d, which it follows, did not succeed" % bad[0]
			continue
		pending = [n for n in job["after"] if states.get(n, "done") != "done"]
		if pending:
			out["why"][number] = "waits for job " + ", ".join(map(str, pending))
			continue
		if state.get("paused"):
			out["why"][number] = "the queue is paused"
			continue
		allowed = [m for m in rows if not why_never(job, m)]
		if not allowed:
			out["why"][number] = "no machine may run it now"
			continue
		waited = now - job["waiting_since"]
		away = all(m["state"] in ("offline", "paused") for m in allowed if not m["last_resort"])
		usable = [m for m in allowed if not m["last_resort"] or away
		          or m["_runner"].get("last_resort_minutes") and waited >= m["_runner"]["last_resort_minutes"] * 60]
		texts = []
		for m in usable:
			if m["name"] in held_for:
				why = "keeps room for job %d" % held_for[m["name"]]
			elif m["name"] in taken:
				why = "starts another job first"
			else:
				why = _no_room(job, m)
			if why is None:
				out["start"].append((number, m["name"]))
				taken.add(m["name"])
				break
			texts.append("%s: %s" % (m["label"], why))
		else:
			out["why"][number] = "; ".join(texts) or "only a last-resort machine may take it, not yet"
			if waited >= cfg["starve_minutes"] * 60:	# a big job must not be passed for ever: one machine drains for it
				for m in usable:
					if m["state"] in ("online", "busy", "over_limit") and m["name"] not in held_for:
						held_for[m["name"]] = number
						break
	return out
