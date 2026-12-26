"""Which waiting job starts where. No files, no processes: the queue state, the machine settings, the last looks and the run
history go in."""
import random
import time

from smk.jobqueue import estimate

# why a waiting job does not start: the kinds the queue counts the time of, in plain words
REASONS = {"place": "no free place", "cpus": "processors taken", "memory": "not enough memory", "load": "load or processor pressure",
           "disk": "disk space or disk pressure", "power": "machine on battery", "offline": "machine not reachable",
           "paused": "paused", "quiet": "a quiet run holds the machine", "held": "room kept for another job",
           "order": "another job goes first", "faster": "waits for the machine where it ends first",
           "pinned": "--only or --not kept it from a machine with room", "after": "waits for another job",
           "never": "no machine may run it now"}
SEARCH_MOVES = 3000	# orders looked at in one look, at most; search_ms bounds the time as well


def order(job):
	"""Highest priority first, then first come."""
	return -job["priority"], job.get("rank", job["id"]), job["id"]


def note_wait(job, kind, now):
	"""Record that the waiting job JOB is held back by KIND (None: by nothing any more); seconds are summed per kind."""
	row = job.get("blocked") or {"kind": None, "since": now, "sum": {}}
	if kind == row["kind"]:
		return
	if row["kind"]:
		row["sum"][row["kind"]] = round(row["sum"].get(row["kind"], 0) + max(now - row["since"], 0), 1)
	row.update(kind=kind, since=now)
	job["blocked"] = row


def waits(job, now):
	"""{kind: seconds} of JOB so far, the open stretch included."""
	row = job.get("blocked") or {}
	out = dict(row.get("sum") or {})
	if row.get("kind") and job["state"] == "waiting":
		out[row["kind"]] = out.get(row["kind"], 0) + max(now - row["since"], 0)
	return out


def waits_text(job, now):
	"""The waits of JOB in plain words, the longest first; None when there are none worth a word."""
	rows = sorted(((s, k) for k, s in waits(job, now).items() if s >= 1), reverse=True)
	return ", ".join("%s %s" % ("%d s" % s if s < 90 else "%d min" % round(s / 60), REASONS.get(k, k)) for s, k in rows) or None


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
		# background jobs hold no place and no processors, where the machine can weigh them down (cgroup v2)
		background = [j for j in held if look.get("cgroup2") and j.get("class") == "background"]
		main = [j for j in held if j not in background]
		cpus = r.get("cpus") or look.get("cpus") or 1
		row = {"name": r["name"], "label": r.get("label") or r["name"], "kind": "ssh" if r.get("ssh") else "local",
		       "tags": sorted(set(r.get("tags") or ()) | ({look["os"]} if look.get("os") else set())), "cpus": cpus,
		       "load1": _two(look.get("load1")), "max_load": r.get("max_load", cpus), "mem_total_gb": look.get("mem_total_gb"),
		       "mem_free_gb": _two(look.get("mem_free_gb")), "disk_free_gb": look.get("disk_free_gb"), "min_disk_gb": r.get("min_disk_gb", 5),
		       "pressure": _two(look.get("psi_cpu")), "background": len(background),
		       "slots": r.get("slots", 1), "slots_used": len(main), "last_resort": bool(r.get("last_resort")),
		       "running": [j["id"] for j in held], "last_seen": look.get("last_seen"), "_runner": r, "_held": main, "_background": background,
		       "_look": look}
		# the load average and the free memory lag behind a start
		fresh = [j for j in held if now - (j.get("started_ts") or now) < cfg["fresh_seconds"]]
		load = (look.get("load1") or 0) + sum(j["cpus"] for j in fresh if j not in background)
		mem = look.get("mem_free_gb")
		mem = None if mem is None else mem - sum(j["mem_gb"] for j in fresh)
		row["_mem"] = mem
		# a main job starts as if no background job were there: the watch on the machine ends them when memory runs short
		used = look.get("run_mem_gb") or {}	# only what they hold now can be taken back
		row["_mem_main"] = None if mem is None else mem + sum(used.get(j.get("run"), 0) for j in background)
		disk = None
		if look.get("disk_free_gb") is not None and look["disk_free_gb"] < row["min_disk_gb"]:
			disk = "%.0f GB disk free, at least %g" % (look["disk_free_gb"], row["min_disk_gb"])
		row["_disk"] = disk
		if r["name"] in (state.get("paused_machines") or ()):
			row["state"], row["reason"], row["_kind"] = "paused", "paused by hand", "paused"
		elif not look.get("ok"):
			row["state"], row["reason"], row["_kind"] = "offline", look.get("error") or "not looked at yet", "offline"
		elif look.get("quiet"):
			row["state"], row["reason"], row["_kind"] = "busy", "a quiet heavy run holds this machine", "quiet"
		elif row["slots_used"] >= row["slots"]:
			row["state"], row["reason"], row["_kind"] = "busy", "all %d places are taken" % row["slots"], "place"
		else:
			over = []
			psi = look.get("psi_cpu") if r.get("pressure", True) else None
			if psi is not None:	# processor pressure: programs that wait for a disk do not count, unlike in the load average
				limit = r.get("max_pressure", cfg["max_pressure"])
				if psi >= limit and not background:	# their own waiting is pressure too, and takes nothing from a main job
					over.append(("load", "processor pressure %.0f %%, limit %g" % (psi, limit)))
			elif look.get("load1", 0) is None:
				over.append(("load", "the load cannot be read"))
			elif load >= row["max_load"]:
				over.append(("load", "load %.2f, limit %g" % (load, row["max_load"])))
			if row["_mem_main"] is not None and row["_mem_main"] < r.get("min_mem_gb", 1):
				over.append(("memory", "%.2f GB memory free, at least %g" % (row["_mem_main"], r.get("min_mem_gb", 1))))
			if disk:
				over.append(("disk", disk))
			if r.get("needs_power") and look.get("power") is False:
				over.append(("power", "runs on battery"))
			row["state"], row["reason"] = ("over_limit", "; ".join(t for _, t in over)) if over else ("online", "free")
			row["_kind"] = over[0][0] if over else None
		rows.append(row)
	return rows


def weighted(job, history):
	"""JOB with the processors and memory its last runs really used; --cpus and --mem are only the first guess."""
	found = estimate.weights(history, job)
	more = {}
	if "cpus" in found:
		more["cpus"] = max(1, round(found["cpus"]))
	if "mem_gb" in found:
		more["mem_gb"] = round(found["mem_gb"] * 1.1, 2)
	if "mem_gb" in more:
		more["asked_mem_gb"] = job["mem_gb"]
	return dict(job, **more) if more else job


def declared(job):
	"""JOB with no more memory than it asked for: a measured peak never decides whether a machine may run the job at all."""
	return dict(job, mem_gb=min(job["mem_gb"], job.get("asked_mem_gb", job["mem_gb"])))


def alone(job, m):
	"""The measured memory limits what shares a machine: where nothing runs, the declared need counts."""
	return job if m["_held"] or m["_background"] else declared(job)


def _fit(job, m, disk_heavy):
	"""How well JOB fits the free share of M: the dot product of its weights and what is free there."""
	cpus = max(m["cpus"], 1)
	total = m["mem_total_gb"] or 1
	free_cpu = 1 - sum(j["cpus"] for j in m["_held"]) / cpus
	free_mem = (m["_mem_main"] if m["_mem_main"] is not None else total) / total
	free_disk = 1 - (m["_look"].get("psi_io") or 0) / 100
	return job["cpus"] / cpus * free_cpu + job["mem_gb"] / total * free_mem + (1.0 if disk_heavy else 0.0) * free_disk


def why_never(job, m, pins=True):
	"""Why the machine M may never run JOB, or None. PINS False: --only and --not are left aside."""
	r = m["_runner"]
	if pins and job["only"] and m["name"] not in job["only"]:
		return "not named by --only"
	if pins and m["name"] in job["not"]:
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


def _is_background(job, m):
	return job.get("class") == "background" and bool(m["_look"].get("cgroup2"))


def _no_room(job, m, cfg):
	"""(kind, text) of why JOB cannot start on M now, or None."""
	r = m["_runner"]
	if job.get("quiet_only") and (m["_held"] or m["_background"]):
		return "memory", "ended for memory %d times: waits until nothing else runs there" % job.get("evictions", 0)
	if job.get("disk") == "heavy":
		psi, limit = m["_look"].get("psi_io"), r.get("max_disk_pressure", cfg["max_disk_pressure"])
		if psi is not None and psi >= limit:
			return "disk", "disk pressure %.0f %%, limit %g" % (psi, limit)
	background = _is_background(job, m)
	if background:	# no place and no processors: memory, disk and the number of such jobs bound it
		if m["state"] in ("paused", "offline") or m["_kind"] == "quiet":
			return m["_kind"], m["reason"]
		if m["_disk"]:
			return "disk", m["_disk"]
		if len(m["_background"]) >= r.get("background", 2):
			return "place", "all %d places for background jobs are taken" % r.get("background", 2)
	else:
		if m["state"] != "online":
			return m["_kind"], m["reason"]
		if sum(j["cpus"] for j in m["_held"]) + job["cpus"] > m["cpus"]:
			return "cpus", "processors are taken"
	mem = m["_mem"] if background else m["_mem_main"]
	if mem is not None and mem - job["mem_gb"] < r.get("min_mem_gb", 1):
		return "memory", "not enough free memory"
	return None


def _kept(state, job, m, now, seconds):
	"""The text when the last free room of M is kept for the next test of another agent, else None."""
	row = (state.get("kept") or {}).get(m["name"])
	if not row or row["until"] <= now or job.get("agent") == row["agent"] or seconds <= row["until"] - now:
		return None	# nothing kept, its own agent, or short enough to be over before the place is wanted
	full = len(m["_held"]) + 1 >= m["slots"] or sum(j["cpus"] for j in m["_held"]) + job["cpus"] + row["cpus"] > m["cpus"]
	return "keeps a place for the next test of %s" % row["agent"] if full else None


# ---- the order: a plan of all waiting jobs on estimated times ----

def _earliest(busy, m, job, seconds, now):
	"""The first moment from NOW at which JOB fits on M for SECONDS beside the runs BUSY [(start, end, cpus)]."""
	for start in sorted({now} | {end for _, end, _ in busy if end > now}):
		points = [start] + [s for s, _, _ in busy if start < s < start + seconds]
		if all(sum(1 for s, e, _ in busy if s <= p < e) < m["slots"] and
		       sum(c for s, e, c in busy if s <= p < e) + job["cpus"] <= m["cpus"] for p in points):
			return start
	return None


def _cost(sequence, table, busy, now, bound):
	"""(seconds waited beyond the bound, sum of slowdowns) of the plan that SEQUENCE gives; TABLE = {job id: [(machine row, seconds)]}."""
	taken = {name: list(rows) for name, rows in busy.items()}
	over, slow = 0.0, 0.0
	for job in sequence:
		best = None
		for m, seconds in table[job["id"]]:
			start = _earliest(taken[m["name"]], m, job, seconds, now)
			if start is not None and (best is None or start + seconds < best[0]):
				best = (start + seconds, start, m["name"], seconds)
		if best is None:
			continue
		end, start, name, seconds = best
		taken[name].append((start, end, job["cpus"]))
		waited = start - job["waiting_since"]
		over += max(waited - bound, 0)
		slow += (waited + seconds) / max(seconds, 600)
	return over, slow


def search(jobs, table, busy, now, cfg, end=None):
	"""JOBS (of one priority, in waiting order) in the order whose plan costs least: greedy moves from the waiting order, then from
	random orders, until the moves or the time (END: the deadline of the whole look) are used up. The same input gives the same answer while the time suffices."""
	if len(jobs) < 2:
		return jobs
	bound = cfg["wait_bound_minutes"] * 60
	source = random.Random(sum(j["id"] * (n + 1) for n, j in enumerate(jobs)))
	end, left = end or time.perf_counter() + cfg["search_ms"] / 1000, [SEARCH_MOVES]

	def price(sequence):
		left[0] -= 1
		return _cost(sequence, table, busy, now, bound)

	def spent():
		return left[0] <= 0 or time.perf_counter() > end

	if time.perf_counter() > end:
		return jobs
	best, best_cost, start = list(jobs), price(jobs), list(jobs)
	for _ in range(8):
		if spent():
			break
		current, value = start, price(start)
		while not spent():
			found = None
			for i in range(len(current)):
				if spent():
					break
				for k in range(len(current)):
					if spent():
						break
					if i == k:
						continue
					other = current[:]
					other.insert(k, other.pop(i))
					cost = price(other)
					if cost < value:
						found, value = other, cost
			if not found:
				break
			current = found
		if value < best_cost:
			best, best_cost = current, value
		if spent():
			break
		start = source.sample(jobs, len(jobs))
	return best


def _ordered(waiting, rows, history, speeds, disks, cfg, now, state):
	"""The waiting jobs in the order they are tried: priority is hard, background jobs come last, and within one priority the order
	of the cheapest plan, when every job's time is known from runs."""
	main = [j for j in waiting if j.get("class") != "background"]
	rest = [j for j in waiting if j.get("class") == "background"]
	usable = [m for m in rows if m["state"] not in ("offline", "paused") and not m["last_resort"]]
	table, known = {}, set()
	for job in main:
		pairs = [(m, estimate.estimate(history, job, m["name"], speeds, disks)) for m in usable if not why_never(declared(job), m)]
		table[job["id"]] = [(m, seconds) for m, (seconds, _) in pairs]
		if pairs and all(real for _, (_, real) in pairs):
			known.add(job["id"])
	busy = {}
	for m in usable:
		busy[m["name"]] = [(now, max(now + 60, (j.get("started_ts") or now) + estimate.estimate(history, j, m["name"], speeds)[0]), j["cpus"])
		                   for j in m["_held"]]
	out, end = [], time.perf_counter() + cfg["search_ms"] / 1000
	for priority in sorted({j["priority"] for j in main}, reverse=True):
		group = [j for j in main if j["priority"] == priority]
		if all(j["id"] in known for j in group):
			group = search(group, table, busy, now, cfg, end)
		out += group
	return out + rest


def _ends(job, m, history, speeds, disks, now):
	"""(when JOB would end on M if it started there as soon as its room is free, known from runs); (None, False) when the room does
	not depend on jobs that end."""
	seconds, real = estimate.estimate(history, job, m["name"], speeds, disks)
	busy = []
	for j in m["_held"]:
		used, sure = estimate.estimate(history, j, m["name"], speeds)
		busy.append((now, max(now + 60, (j.get("started_ts") or now) + used), j["cpus"]))
		real = real and sure
	start = _earliest(busy, m, job, seconds, now)
	return (None, False) if start is None else (start + seconds, real)


def plan(state, rows, cfg, now=None, history=None):
	"""{"start": [(job id, machine)], "cancel": {job id: why}, "why": {job id: text}, "kind": {job id: kind of REASONS}}; at most one
	start per machine and look."""
	now = now or time.time()
	history = history or {}
	profiles = {m["name"]: m["_look"].get("profile") or {} for m in rows}
	speeds = {m["name"]: m["_runner"].get("speed") or profiles[m["name"]].get("speed") or 1 for m in rows}
	disks = {name: p.get("sync_ms") for name, p in profiles.items()}
	out = {"start": [], "cancel": {}, "why": {}, "kind": {}}
	states = {j["id"]: j["state"] for j in state["jobs"]}
	taken, held_for = set(), {}
	waiting = []
	for job in sorted((j for j in state["jobs"] if j["state"] == "waiting" and "start" not in j), key=order):	# agent rows: starts.py
		number = job["id"]
		bad = [n for n in job["after"] if states.get(n) in ("failed", "cancelled")]
		pending = [n for n in job["after"] if states.get(n, "done") != "done"]
		if bad:
			out["cancel"][number] = out["why"][number] = "job %d, which it follows, did not succeed" % bad[0]
		elif pending:
			out["why"][number], out["kind"][number] = "waits for job " + ", ".join(map(str, pending)), "after"
		elif state.get("paused"):
			out["why"][number], out["kind"][number] = "the queue is paused", "paused"
		else:
			waiting.append(job)
	for job in _ordered([weighted(j, history) for j in waiting], rows, history, speeds, disks, cfg, now, state):
		number = job["id"]
		allowed = [m for m in rows if not why_never(declared(job), m)]
		if not allowed:
			out["why"][number], out["kind"][number] = "no machine may run it now", "never"
			continue
		waited = now - job["waiting_since"]
		away = all(m["state"] in ("offline", "paused") for m in allowed if not m["last_resort"])
		usable = [m for m in allowed if not m["last_resort"] or away
		          or m["_runner"].get("last_resort_minutes") and waited >= m["_runner"]["last_resort_minutes"] * 60]
		texts, kinds, free, later, blocked_on = [], [], [], [], {}
		for m in usable:
			seconds, real = estimate.estimate(history, job, m["name"], speeds, disks)
			kept = _kept(state, job, m, now, seconds) if waited < cfg["starve_minutes"] * 60 else None
			if m["name"] in held_for and not _is_background(job, m):
				why = "held", "keeps room for job %d" % held_for[m["name"]]
			elif m["name"] in taken:
				why = "order", "starts another job first"
			else:
				why = _no_room(alone(job, m), m, cfg) or (("held", kept) if kept else None)
			if why is None:
				free.append((now + seconds, real, m))
				continue
			texts.append("%s: %s" % (m["label"], why[1]))
			kinds.append(why[0])
			blocked_on[m["name"]] = why[0]
			if why[0] in ("place", "cpus") and not _is_background(job, m):
				end, sure = _ends(job, m, history, speeds, disks, now)
				if end is not None and sure:
					later.append((end, m))
		disk_heavy = estimate.heavy(history, job)
		# a last-resort machine also takes a job where it is clearly the best: at most one, and while its own programs are quiet
		if free:
			soonest = min(end for end, _, _ in free)
			for m in allowed:
				if m["last_resort"] and m not in usable and m["name"] not in taken and not m["_held"] and not _no_room(alone(job, m), m, cfg):
					seconds, real = estimate.estimate(history, job, m["name"], speeds, disks)
					quiet = (m["_look"].get("load1") or 0) < m["max_load"] / 2
					if real and quiet and all(r for _, r, _ in free) and (seconds < 300 or disk_heavy) and seconds < (soonest - now) * 0.5:
						free.append((now + seconds, real, m))
		if free:
			end, real, best = min(free, key=lambda row: row[0])	# the first of equals: the order of the machine list
			if real and cfg["best_fit"]:	# among machines that end about as soon, the best fit
				near = [row for row in free if row[0] - now <= (end - now) * 1.1]
				end, real, best = max(near, key=lambda row: _fit(job, row[2], disk_heavy))
			sooner = min(later, key=lambda row: row[0], default=None)
			# a clearly sooner end on a machine that is busy now is worth the wait, when both times are measured
			if real and sooner and sooner[0] - now < (end - now) * 0.7 and waited < cfg["starve_minutes"] * 60:
				out["why"][number] = "ends sooner on %s when it has room" % sooner[1]["label"]
				out["kind"][number] = "faster"
				held_for.setdefault(sooner[1]["name"], number)
				continue
			out["start"].append((number, best["name"]))
			taken.add(best["name"])
			continue
		out["why"][number] = "; ".join(texts) or "only a last-resort machine may take it, not yet"
		out["kind"][number] = kinds[0] if kinds else "place"
		if (job["only"] or job["not"]) and any(m["name"] not in taken and m["name"] not in held_for and not m["last_resort"]
		                                       and not why_never(declared(job), m, pins=False) and not _no_room(alone(job, m), m, cfg) for m in rows if m not in allowed):
			out["kind"][number] = "pinned"
		# a big job must not be passed for ever: one machine drains for it
		if waited >= cfg["starve_minutes"] * 60 and job.get("class") != "background":
			for m in usable:
				# only where running jobs stand before it: their end can make room, an idle machine only waits, and their end
				# changes nothing about the power or the disk
				if (m["state"] in ("online", "busy", "over_limit") and m["name"] not in held_for
				    and (m["_held"] or m["_background"]) and blocked_on.get(m["name"]) not in ("power", "disk")):
					held_for[m["name"]] = number
					break
	return out
