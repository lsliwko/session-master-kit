"""Which waiting job starts where. No files, no processes: the queue state, the machine settings, the last looks and the run
history go in."""
import itertools
import time

from smk.jobqueue import estimate

STOPPING = "emergency stop requested"
STOPPED = "stopped, settled after the resume"
# why a waiting job does not start: the kinds the queue counts the time of, in plain words
REASONS = {"place": "no free place", "cpus": "processors taken", "memory": "not enough memory", "load": "load or processor pressure",
           "disk": "disk space or disk pressure", "power": "machine on battery", "offline": "machine not reachable",
           "paused": "paused", "quiet": "a quiet run holds the machine", "held": "room kept for another job", "hand": "held by hand",
           "order": "another job goes first", "faster": "waits for the machine where it ends first",
           "pinned": "--only or --not kept it from a machine with room", "after": "waits for another job",
           "never": "no machine may run it now"}
SEARCH_MOVES = 3000	# orders looked at in one look, at most; search_ms bounds the time as well
ALL_ORDERS = 6	# up to this many waiting jobs every order is tried first
DRAIN_AFTER = 90 * 60	# a job for a whole machine has one drained after this wait, however many jobs wait, seconds
FULL_SECONDS = 600	# a machine on which the folder of a job did not fit is asked again after this time
ROUND = 30.0	# waiting jobs are planned again at least this often, seconds
SHORT = 90.0	# idle time counts in steps of this: a held run is expected to need 60 s more at least, so such a wait is no loss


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
		active = [j for j in state["jobs"] if j["state"] in ("copying", "running") and j["machine"] == r["name"]]
		held = [j for j in active if not (j.get("why") == STOPPED and j.get("outs"))]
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
		       "running": [j["id"] for j in active], "last_seen": look.get("last_seen"), "_runner": r, "_held": main, "_background": background,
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


def soft(job):
	"""The machines the job would like: --prefer."""
	return job.get("prefer") or []


def on(job, m):
	"""JOB as it runs on M: one that needs a machine alone takes all its processors."""
	return dict(job, cpus=m["cpus"]) if job.get("alone") else job


def weighted(job, history):
	"""JOB with the processors and memory its last runs really used; --cpus and --mem are only the first guess."""
	found = estimate.weights(history, job)
	more = {}
	if "cpus" in found and not job.get("alone"):
		more["cpus"] = max(1, round(found["cpus"]))
	if "mem_gb" in found:
		more["mem_gb"] = max(job["mem_gb"], round(found["mem_gb"] * 1.1, 2))	# --mem is the least it is planned with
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
	if (r.get("cpus") or m["_look"].get("cpus")) and job["cpus"] > m["cpus"]:	# also a job which takes the machine alone: N is the least it needs
		return "has %d processors, the job needs %d" % (m["cpus"], job["cpus"])
	if m["mem_total_gb"] and job["mem_gb"] > m["mem_total_gb"]:
		return "has %.1f GB memory, the job needs %g" % (m["mem_total_gb"], job["mem_gb"])
	return None


def refused(job, rows):
	return {m["name"]: why for m in rows for why in [why_never(job, m)] if why}


def _is_background(job, m):
	return job.get("class") == "background" and bool(m["_look"].get("cgroup2"))


def _whole(job, m):
	"""True for a main job that takes all processors of M: it and background jobs keep away from each other."""
	return job.get("class") != "background" and (bool(job.get("alone")) or 1 < m["cpus"] <= job["cpus"])


def _no_room(job, m, cfg):
	"""(kind, text) of why JOB cannot start on M now, or None."""
	r = m["_runner"]
	if job.get("full") and job["full"].get(m["name"], 0) > time.time():
		return "disk", "its folder did not fit there, asked again after %d minutes" % (FULL_SECONDS / 60)
	if any(j.get("quiet_only") for j in m["_held"] + m["_background"]):
		return "quiet", "a background job runs alone"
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
		if r.get("needs_power") and m["_look"].get("power") is False:	# also when "all places are taken" hides it above
			return "power", "runs on battery"
		if m["_disk"]:
			return "disk", m["_disk"]
		big = next((j for j in m["_held"] if _whole(j, m)), None)
		if big:
			return "quiet", "job %d has the whole machine" % big["id"]
		if len(m["_background"]) >= r.get("background", 2):
			return "place", "all %d places for background jobs are taken" % r.get("background", 2)
	else:
		if m["state"] != "online":
			return m["_kind"], m["reason"]
		if sum(j["cpus"] for j in m["_held"]) + on(job, m)["cpus"] > m["cpus"]:
			return "cpus", "processors are taken"
		if m["_background"] and _whole(job, m):
			return "cpus", "needs the whole machine, %d background jobs run there" % len(m["_background"])
	mem = m["_mem"] if background else m["_mem_main"]
	if mem is None and job.get("asked_mem_gb", job["mem_gb"]) > 0:
		return "memory", "free memory cannot be read"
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


def _busy_end(job, seconds, now):
	"""Estimated end of a running job. An overrun gets a quarter of its elapsed time, up to its time limit."""
	start = job.get("started_ts") or now
	end = start + seconds
	if end > now:
		return max(now + 60, end)
	return min(now + max(60, (now - start) / 4), max(now, start + (job.get("minutes") or 60) * 60))


def _empties(m, history, speeds, now):
	"""When all running jobs of M have ended; None when that hangs on a held place, whose work runs outside and has no known end."""
	when = now
	for j in m["_held"] + m["_background"]:
		seconds, real = estimate.estimate(history, j, m["name"], speeds)
		end = (j.get("started_ts") or now) + seconds
		if j.get("argv", [])[:2] == ["env", "QUEUE_HOLD=1"] and not (real and end > now):
			return None
		when = max(when, _busy_end(j, seconds, now))
	return when


def _passes(job, seconds, real, first, m, history, speeds, cfg, now):
	"""True when JOB may start on M although M is drained for the job FIRST: it is over before the machine is empty; or nobody
	can tell, or M is under half used, and FIRST has not waited wait_bound_minutes; or only a held place, with no known end, stands
	before FIRST and JOB is over within held_wait_minutes or has waited that long. A background job counts in no use of M: it passes
	only when it is over in time or the end of a held place is not known."""
	when = _empties(m, history, speeds, now)
	if real and when is not None and now + seconds <= when:
		return True
	if now - first["waiting_since"] < cfg["wait_bound_minutes"] * 60:
		if when is None or job.get("class") != "background" and (not real or 2 * sum(j["cpus"] for j in m["_held"]) < m["cpus"]):
			return True
	limit = cfg["held_wait_minutes"] * 60
	return when is None and (real and seconds <= limit or waits(job, now).get("held", 0) >= limit)


# ---- the plan: all waiting jobs over all machines, on estimated times ----

def _earliest(busy, m, job, seconds, now):
	"""The first moment from NOW at which JOB fits on M for SECONDS beside the runs BUSY [(start, end, cpus)]."""
	for start in sorted({now} | {end for _, end, _ in busy if end > now}):
		points = [start] + [s for s, _, _ in busy if start < s < start + seconds]
		if all(sum(1 for s, e, _ in busy if s <= p < e) < m["slots"] and
		       sum(c for s, e, c in busy if s <= p < e) + job["cpus"] <= m["cpus"] for p in points):
			return start
	return None


def _place(sequence, table, busy, now):
	"""Each job of SEQUENCE where it ends first beside those before it: ({job id: (machine, start, seconds)}, the runs per machine)."""
	taken, out = {name: list(rows) for name, rows in busy.items()}, {}
	for job in sequence:
		best = None
		for m, seconds in table[job["id"]]:
			start = _earliest(taken.setdefault(m["name"], []), m, on(job, m), seconds, now)
			key = None if start is None else (start + seconds, bool(soft(job)) and m["name"] not in soft(job))
			if key and (best is None or key < best[0]):
				best = (key, m, start, seconds)
		if best:
			_, m, start, seconds = best
			taken[m["name"]].append((start, start + seconds, on(job, m)["cpus"]))
			out[job["id"]] = (m["name"], start, seconds)
	return out, taken


def _idle(sequence, eligible, placed, taken, now):
	"""Seconds in which a machine runs nothing while a job it may run still waits, summed over the machines."""
	until = {}
	for job in sequence:
		if job["id"] in placed:
			for m, _ in eligible[job["id"]]:
				until[m["name"]] = max(until.get(m["name"], now), placed[job["id"]][1])
	total = 0.0
	for name, end in until.items():
		done = now
		for start, stop, _ in sorted(taken.get(name) or ()):
			total += max(min(start, end) - done, 0)
			done = max(done, min(stop, end))
		total += max(end - done, 0)
	return total


def _cost(sequence, table, busy, now, bound, eligible=None):
	"""What the plan that SEQUENCE gives costs, compared in this order: seconds waited beyond BOUND, idle time of machines while jobs
	wait (steps of SHORT), the sum of slowdowns, jobs away from the machine they like. TABLE = {job id: [(machine row, seconds)]}; ELIGIBLE:
	the machines each job may run on, where TABLE narrows them."""
	placed, taken = _place(sequence, table, busy, now)
	over, slow, away = 0.0, 0.0, 0
	for job in sequence:
		if job["id"] not in placed:
			continue
		name, start, seconds = placed[job["id"]]
		waited = start - job["waiting_since"]
		over += max(waited - bound, 0)
		slow += (waited + seconds) / max(seconds, 600)
		away += bool(soft(job)) and name not in soft(job)
	return over, int(_idle(sequence, eligible or table, placed, taken, now) // SHORT), slow, away


def _group(job):
	"""Jobs change places only within one group."""
	return job.get("_group", job.get("priority"))


def search(jobs, table, busy, now, cfg, end=None):
	"""(order, table) of the cheapest plan found for JOBS (in waiting order): the longest first, then with few jobs every order, then
	single moves of a job to another place in the order or to another machine, until the moves or the time (END: the deadline of
	the whole look) are used up. The returned table is narrowed where a job was moved to a machine."""
	if not jobs:
		return jobs, table
	bound = cfg["wait_bound_minutes"] * 60
	end, left = end or time.perf_counter() + cfg["search_ms"] / 1000, [SEARCH_MOVES]

	def price(sequence, rows):
		left[0] -= 1
		return _cost(sequence, rows, busy, now, bound, table)

	def spent():
		return left[0] <= 0 or time.perf_counter() > end

	if time.perf_counter() > end:
		return jobs, table
	groups = []
	for job in jobs:
		if _group(job) not in groups:
			groups.append(_group(job))

	def grouped(sequence):
		return sorted(sequence, key=lambda j: groups.index(_group(j)))

	longest = grouped(sorted(jobs, key=lambda j: -min((s for _, s in table[j["id"]]), default=0)))
	best, rows = longest, table
	value = price(best, rows)
	orders = itertools.permutations(jobs) if len(jobs) <= ALL_ORDERS else [tuple(jobs)]
	for found in orders:
		if spent():
			break
		found = list(found)
		if found != grouped(found):
			continue
		cost = price(found, rows)
		if cost < value:
			best, value = found, cost
	improved = True
	while improved and not spent():
		improved = False
		for i in range(len(best)):
			number = best[i]["id"]
			moves = [(None, k) for k in range(len(best)) if k != i and _group(best[k]) == _group(best[i])]
			moves += [(pair, None) for pair in table[number] if len(table[number]) > 1]
			for pair, k in moves:
				if spent():
					break
				other, narrowed = best[:], rows
				if pair:
					narrowed = dict(rows)
					narrowed[number] = [pair]
				else:
					other.insert(k, other.pop(i))
				cost = price(other, narrowed)
				if cost < value:
					best, rows, value, improved = other, narrowed, cost, True
					break
			if improved or spent():
				break
	return best, rows


def _usable(job, allowed, now):
	"""The machines of ALLOWED that JOB may take now: a last-resort one only when no other is there, or after its own wait."""
	away = all(m["state"] in ("offline", "paused") for m in allowed if not m["last_resort"])
	waited = now - job["waiting_since"]
	return [m for m in allowed if not m["last_resort"] or away
	        or m["_runner"].get("last_resort_minutes") and waited >= m["_runner"]["last_resort_minutes"] * 60]


def _overdue(job, cfg, now):
	return now - job["waiting_since"] >= cfg["wait_bound_minutes"] * 60


def _ordered(waiting, rows, history, speeds, disks, cfg, now, state):
	"""(the waiting jobs in the order they are tried, {job id: (machine, planned start, seconds)}). Priority is hard, then come the
	jobs that waited past wait_bound_minutes, oldest first. Background jobs come last, among themselves by the same rule and then the job
	whose agent has the fewest jobs running (fair_agents). After starve_minutes a job meets no kept place."""
	main = [j for j in waiting if j.get("class") != "background"]
	rest = [j for j in waiting if j.get("class") == "background"]
	runs = [j.get("agent") for j in state["jobs"] if j["state"] in ("copying", "running")] if cfg["fair_agents"] else []
	rest.sort(key=lambda j: (-j["priority"], 0, j["waiting_since"]) if _overdue(j, cfg, now) else (-j["priority"], 1, runs.count(j.get("agent"))))	# stable
	starve = cfg["starve_minutes"] * 60
	table = {}
	for job in main:
		waited = now - job["waiting_since"]
		job["_group"] = (-job["priority"], 0, job["waiting_since"], job["id"]) if _overdue(job, cfg, now) else (-job["priority"], 1)
		pairs = []
		for m in _usable(job, [m for m in rows if not why_never(declared(job), m)], now):
			if m["state"] in ("offline", "paused"):
				continue
			why = _no_room(alone(job, m), m, cfg)
			seconds = estimate.estimate(history, job, m["name"], speeds, disks)[0]
			if why and why[0] not in ("place", "cpus") or waited < starve and _kept(state, job, m, now, seconds):
				continue	# nobody knows when this ends
			if job.get("copied") == m["name"]:	# its files are there already
				seconds = max(seconds - (job.get("copy_s") or 0), 1)
			pairs.append((m, seconds))
		table[job["id"]] = pairs
	busy = {}
	for m in rows:
		busy[m["name"]] = [(now, _busy_end(j, estimate.estimate(history, j, m["name"], speeds)[0], now), j["cpus"])
		                   for j in m["_held"]]
	main.sort(key=_group)	# stable: the waiting order within a group
	sequence, narrowed = search(main, table, busy, now, cfg)
	return sequence + rest, _place(sequence, narrowed, busy, now)[0]


# ---- a job which needs a whole machine, first in line for it ----

def _line(job, cfg, now):
	"""The place of JOB in line, whatever order the plan tries: priority (`queue first`), main before background, the overdue oldest first."""
	late = _overdue(job, cfg, now)
	return (-job["priority"], job.get("class") == "background", 0 if late else 1,
	        job["waiting_since"] if late else job.get("rank", job["id"]), job["id"])


def _named_end(m, now):
	"""When the last running job of M ends by the time it named (--minutes)."""
	return max([(j.get("started_ts") or now) + (j.get("minutes") or 60) * 60 for j in m["_held"] + m["_background"]], default=now)


def _claims(line, rows, history, speeds, disks, cfg, now, state):
	"""{machine: job} which starts no other job behind that one in LINE: it needs the whole machine and no job ahead of it waits for
	that machine. One machine per such job: one where it can start now, else the one whose running jobs end first by their named times."""
	claims, wanted = {}, set()
	for job in line:
		may = [m for m in _usable(job, [m for m in rows if not why_never(declared(job), m)], now)
		       if m["state"] not in ("paused", "offline") and m["name"] not in wanted]
		wanted.update(m["name"] for m in may if not _whole(job, m))
		free, busy = [], []
		for m in may:
			if not _whole(job, m) or m["name"] in claims:
				continue
			why = _no_room(alone(job, m), m, cfg)
			seconds = estimate.estimate(history, job, m["name"], speeds, disks)[0]
			if not why and not (now - job["waiting_since"] < cfg["starve_minutes"] * 60 and _kept(state, job, m, now, seconds)):
				free.append(m)
			elif (m["_held"] or m["_background"]) and (not why or why[0] not in ("power", "disk")):
				busy.append(m)
		if free or busy:
			claims[(free[0] if free else min(busy, key=lambda m: _named_end(m, now)))["name"]] = job
	return claims


SHORT_S = 300	# a check expected to end sooner, with little disk work, is short


def plan(state, rows, cfg, now=None, history=None):
	"""{"start": [(job id, machine)], "cancel": {job id: why}, "why": {job id: text}, "kind": {job id: kind of REASONS}}; at most one
	start per machine and look; "moved": {job id: text} for a start away from the machine the job liked; "drain": {machine: job id} of
	the machines which run empty for a job that needs the whole of one."""
	now = now or time.time()
	history = estimate.Snapshot(history or {})	# of this plan only
	profiles = {m["name"]: m["_look"].get("profile") or {} for m in rows}
	speeds = {m["name"]: m["_runner"].get("speed") or profiles[m["name"]].get("speed") or 1 for m in rows}
	disks = {name: p.get("sync_ms") for name, p in profiles.items()}
	out = {"start": [], "cancel": {}, "why": {}, "kind": {}, "moved": {}, "drain": {}}
	states = {j["id"]: j["state"] for j in state["jobs"]}
	taken, held_for = set(), {}
	short = None	# (machine, job): the memory there waits for this overdue background job
	waiting = []
	for job in sorted((j for j in state["jobs"] if j["state"] == "waiting" and "start" not in j), key=order):	# agent rows: starts.py
		number = job["id"]
		bad = [n for n in job["after"] if states.get(n) in ("failed", "cancelled")]
		pending = [n for n in job["after"] if states.get(n, "done") != "done"]
		if job.get("hold") and (not bad or job.get("why") == STOPPING):
			out["why"][number], out["kind"][number] = "held by hand (`queue release %d`)" % number, "hand"
		elif bad:
			out["cancel"][number] = out["why"][number] = "job %d, which it follows, did not succeed" % bad[0]
		elif pending:
			out["why"][number], out["kind"][number] = "waits for job " + ", ".join(map(str, pending)), "after"
		elif state.get("paused"):
			out["why"][number], out["kind"][number] = "the queue is paused", "paused"
		else:
			waiting.append(job)
	sequence, planned = _ordered([weighted(dict(j), history) for j in waiting], rows, history, speeds, disks, cfg, now, state)
	line = sorted(sequence, key=lambda j: _line(j, cfg, now))
	place = {j["id"]: at for at, j in enumerate(line)}
	claims = _claims(line, rows, history, speeds, disks, cfg, now, state)

	def claimed(job, name):
		"""The job ahead of JOB for which the machine NAME runs empty, or None."""
		first = claims.get(name)
		return first if first and place[first["id"]] < place[job["id"]] else None

	def drained(job, name):
		"""The job behind which JOB is, for which the machine NAME drains after a long wait, or None."""
		first = held_for.get(name)
		return first if first and place[first["id"]] < place[job["id"]] else None

	for job in sequence:
		number = job["id"]
		allowed = [m for m in rows if not why_never(declared(job), m)]
		if not allowed:
			out["why"][number], out["kind"][number] = "no machine may run it now", "never"
			continue
		waited = now - job["waiting_since"]
		usable = _usable(job, allowed, now)
		texts, kinds, free, blocked_on = [], [], [], {}
		for m in usable:
			seconds, real = estimate.estimate(history, job, m["name"], speeds, disks)
			kept = _kept(state, job, m, now, seconds) if waited < cfg["starve_minutes"] * 60 else None
			first = drained(job, m["name"])
			room = _no_room(alone(job, m), m, cfg)
			ahead = claimed(job, m["name"])
			# a gap is filled only by a job which is over, by its named time and its runs, before the last running one is by its
			fills = bool(m["_held"] or m["_background"]) and now + max((job.get("minutes") or 60) * 60, seconds if real else 0) <= _named_end(m, now)
			# the drained machine is named only where the job would have room without that: else the true reason is recorded
			if ahead and not room and not fills:
				why = "held", "keeps room for job %d" % ahead["id"]
			elif first and first["id"] != number and not ahead and not room and not _passes(job, seconds, real, first, m, history, speeds, cfg, now):
				why = "held", "keeps room for job %d" % first["id"]
			elif short and short[0] == m["name"] and not room:	# only background jobs come after it
				why = "held", "keeps memory for job %d" % short[1]
			elif m["name"] in taken:
				why = "order", "starts another job first"
			else:
				why = room or (("held", kept) if kept else None)
			if why is None:
				free.append((now + seconds, real, m))
				continue
			texts.append("%s: %s" % (m["label"], why[1]))
			kinds.append(why[0])
			blocked_on[m["name"]] = why[0]
		disk_heavy = estimate.heavy(history, job)
		# a last-resort machine also takes a job where it is clearly the best: at most one, and while its own programs are quiet
		extra = None
		# the order of the list holds for heavy jobs; a short check takes the machine where it ends first
		in_order = cfg["in_order"] and (disk_heavy or any(estimate.estimate(history, job, m["name"], speeds, disks)[0] >= SHORT_S for m in allowed))
		if free and not in_order:
			soonest = min(end for end, _, _ in free)
			for m in allowed:
				if m["last_resort"] and m not in usable and m["name"] not in taken and not drained(job, m["name"]) and not claimed(job, m["name"]) and (not short or short[0] != m["name"]) and not m["_held"] and not _no_room(alone(job, m), m, cfg):
					seconds, real = estimate.estimate(history, job, m["name"], speeds, disks)
					quiet = (m["_look"].get("load1") or 0) < m["max_load"] / 2
					if real and quiet and all(r for _, r, _ in free) and (seconds < SHORT_S or disk_heavy) and seconds < (soonest - now) * 0.5:
						extra = (now + seconds, real, m)
						free.append(extra)
		if free:
			liked = soft(job)
			name = (planned.get(number) or (None,))[0]
			# else where the plan has it; else where it ends first (the first of equals: the order of the machine list)
			end, real, best = extra or next((row for row in free if row[2]["name"] == name), None) or min(
				free, key=lambda row: (row[0], bool(liked) and row[2]["name"] not in liked))
			if in_order:	# the first machine of the list that can take it, one the job prefers before it
				end, real, best = min(free, key=lambda row: (bool(liked) and row[2]["name"] not in liked, rows.index(row[2])))
			elif real and cfg["best_fit"]:	# among machines that end about as soon, the best fit
				near = [row for row in free if row[0] - now <= (end - now) * 1.1]
				end, real, best = max(near, key=lambda row: _fit(job, row[2], disk_heavy))
			if liked and best["name"] not in liked:
				old = [m for m in rows if m["name"] in liked]
				reason = next((t for t in texts for m in old if t.startswith(m["label"] + ": ")), None)
				out["moved"][number] = "moved from %s to %s, %s" % (", ".join(m["label"] for m in old) or ", ".join(liked), best["label"],
				                                                    reason or "it ends first there")
			if in_order:	# why each earlier machine of the list was passed over
				skipped = ["%s: %s" % (m["label"], why_never(declared(job), m) or next((t.partition(": ")[2] for t in texts if t.startswith(m["label"] + ": ")), "not preferred"))
				           for m in rows[:rows.index(best)] if not (m["last_resort"] and m not in usable)]
				if skipped:
					start = out["moved"].get(number, "in order, started on %s" % best["label"])
					out["moved"][number] = start + "; skipped " + "; ".join(skipped)
			out["start"].append((number, best["name"]))
			taken.add(best["name"])
			for name in [n for n, first in claims.items() if first is job]:	# it runs now: it keeps no machine
				del claims[name]
			continue
		out["why"][number] = "; ".join(texts) or "only a last-resort machine may take it, not yet"
		out["kind"][number] = kinds[0] if kinds else "place"
		if (job["only"] or job["not"]) and any(m["name"] not in taken and m["name"] not in held_for and not m["last_resort"]
		                                       and not why_never(declared(job), m, pins=False) and not _no_room(alone(job, m), m, cfg) for m in rows if m not in allowed):
			out["kind"][number] = "pinned"
		if job.get("class") == "background":
			if not short and _overdue(job, cfg, now):
				# where running jobs hold the memory; the same machine at every look
				found = [m for m in usable if blocked_on.get(m["name"]) == "memory" and (m["_held"] or m["_background"]) and not (
					m["mem_total_gb"] and job["mem_gb"] + m["_runner"].get("min_mem_gb", 1) > m["mem_total_gb"])]
				if found:
					short = max(found, key=lambda m: m["mem_total_gb"] or 0)["name"], number
			continue
		# a job which asks for a whole machine must not be passed for ever: one machine at a time drains for it, while few jobs wait
		few = not cfg["drain_when_waiting"] or len(waiting) < cfg["drain_when_waiting"]
		# behind other jobs in line: it drains a machine only after a long wait
		if waited >= cfg["starve_minutes"] * 60 and (few or waited >= DRAIN_AFTER) and not held_for and not any(j["id"] == number for j in claims.values()):
			# only where running jobs stand before it: their end can make room, an idle machine only waits, and their end
			# changes nothing about the power or the disk
			found = [m for m in usable if on(job, m)["cpus"] >= m["cpus"] and (m["_held"] or m["_background"])
			         and m["name"] not in claims and m["state"] in ("online", "busy", "over_limit") and blocked_on.get(m["name"]) not in ("power", "disk")]
			if found:
				m = min(found, key=lambda m: _empties(m, history, speeds, now) or float("inf"))
				held_for[m["name"]] = job
	started = {number for number, _ in out["start"]}
	out["drain"] = {name: j["id"] for name, j in list(held_for.items()) + list(claims.items())
	                if j["id"] not in started and any(m["name"] == name and (m["_held"] or m["_background"]) for m in rows)}
	return out
