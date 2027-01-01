"""The plan of the day of the recurring tasks: every scheduled task of today with its time and state (done, running, waiting,
still to come). Used by `master.py recurring today` and the Task Loop panel. Python standard library only."""
import time

from smk.base import timefmt
from smk.ledger import access, entries as ledger_entries
from smk.upkeep import crontab


def _working(master, number):
	"""Whether a live worker has the open task NUMBER."""
	from smk.agents import registry, workflows
	return number in workflows.live_tasks() or any(number in ledger_entries.task_ids(e.get("tasks")) and registry.active_agent(e)
	                                               for e in master.read_procs())


def _ended(rn, entry, now):
	"""(time, task) of the runs of today whose task is closed, from the ledger: the state file holds the last run alone."""
	led, day = access.current(rn.M._submod), timefmt.format_local(now, "%Y-%m-%d")
	still = {led.t_num(b) for b in led.t_load()[1]}
	return [(timefmt.parse_utc(ev["ts"]), ev["id"]) for ev in led.ledger_events(False) if ev["kind"] == "t" and ev["event"] == "add"
	        and ev.get("source") == rn.source_of(entry) and ev.get("added") == day and ev["id"] not in still]


def _slot(rn, entry, last, now):
	"""Time of the run which is due now."""
	if "cron" in entry:
		return crontab.next_after(crontab.parse(entry["cron"]), now if last is None else last)
	if "window" in entry:
		start = entry["window"][0]
		begin = rn._day_start(now, start)
		return begin if begin <= now else rn._day_start(now, start, days=-1)
	return now if last is None else min(now, last + entry["every_hours"] * 3600)


def _later(rn, entry, row, now, end):
	"""Times of today which are still to come."""
	if "cron" in entry:
		return [t for t in crontab.on_day(crontab.parse(entry["cron"]), now) if t > now]
	if "window" in entry:
		begin = rn._day_start(now, entry["window"][0])
		return [begin] if begin > now else []
	step = entry["every_hours"] * 3600
	t = row["next"] if row["next"] is not None and row["next"] > now else now + step
	out = []
	while t < end:
		out.append(t)
		t += step
	return out


def today(rn, now=None, *, inbox=None):
	"""Return the rows of today in time order; RN is the recurring_nudges module bound to the master."""
	now = time.time() if now is None else now
	configured, _ = rn.settings()
	described = {r["id"]: r for r in rn.describe(now, inbox=inbox)}
	runs = rn._read_state().get("entries")
	begin, end = rn._day_start(now, 0), rn._day_start(now, 0, days=1)
	out = []

	def add(entry, ts, state, task=None, more=0):
		fmt = "%H:%M" if begin <= ts < end else "%m-%d %H:%M"
		out.append({"id": entry["id"], "title": entry["title"], "ts": ts, "time": time.strftime(fmt, time.localtime(ts)), "state": state,
		            "task": task, "more": more})

	for e in configured:
		if not e["enabled"]:
			continue
		r = described[e["id"]]
		last, task = r["last"], r["task"]
		ended = _ended(rn, e, now) if e["mode"] == "tasks" else []
		for ts, number in ended:
			add(e, ts, "done", number)
		if task or r["post"]:
			add(e, now if last is None else last, "running" if task and _working(rn.M, task) else "waiting", task)
		else:
			if last is not None and last >= begin and not ended:
				add(e, last, "done")
			if r["due"] or r["why"] == "retry pending":
				rec = runs.get(e["id"]) if isinstance(runs, dict) else None
				add(e, _slot(rn, e, rn._last(e, rec if isinstance(rec, dict) else {}), now), "waiting")
		later = _later(rn, e, r, now, end)
		if later:
			add(e, later[0], "still to come", more=len(later) - 1)
	return sorted(out, key=lambda row: (row["ts"], row["id"]))


def lines(rows):
	"""Return the text lines of the rows."""
	return ["%-11s %-13s %s%s%s" % (r["time"], r["state"], r["title"], " (T%d)" % r["task"] if r["task"] else "",
	        " (+%d more today)" % r["more"] if r["more"] else "") for r in rows] or ["no scheduled task today"]
