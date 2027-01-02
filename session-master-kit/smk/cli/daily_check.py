"""`master.py daily-check`: where the time and the tokens of the last 7 days went, and at most three suggestions a day.

Fixed calculations over records the kit keeps already; no model call. Sources: the job queue (queue.json, ended.jsonl, history.json),
the machine metrics, the agent run statistics (agent-runs.jsonl, session-stats.jsonl), the agent registry with its status files, the
review findings (ledger, faults.md of the work folders), the batch review state and optionally the run records of a test runner.

The master's task loop calls `loop_step` every round: it acts on the answers to earlier suggestions, measures accepted ones again a
week after their task is done, and once a day asks the new ones as questions with the choices (a) do it, (b) later, (c) no.

Config (project config file):
  "daily_check": {"enabled": true, "max": 3, "topic": "", "thresholds": {"hours": 2, "tokens": 2000000},
                  "test_history": "", "test_times": ""}
  test_history: JSON {"tests": {NAME: [[epoch, result], ...]}}; test_times: JSON {NAME: seconds}; relative paths are under the
  state folder. enabled=false switches off the daily run and its questions (`daily-check --all` still works).
Only the choice of a button answers a suggestion; free text stays with the master. One lock holds a whole round. A source which could
not be read gives no result: its losses are unknown, not zero.
State: daily-check.json in the state folder. Python standard library only."""
import contextlib
import json
import os
import re
import statistics
import sys
import time

from smk.ledger import access
from smk.base.errors import KitError

M = globals().get("M")	# injected by master._submod()

DAY = 86400.0
WINDOW = 7 * DAY
LATER_S = 14 * DAY
CPU_BUDGET_S = 8.0
DEFAULTS = {"max": 3, "hours": 2.0, "tokens": 2000000.0}
TAIL_BYTES = 40 * 1024 * 1024	# the newest part of a statistics file that is read
CHOICES = "(a) do it: make a task (b) later: ask again in 14 days if the cost is still there (c) no: never suggest this again"
USAGE = "usage: master.py daily-check [--all] [--run]"
# waits that are chosen on purpose or that no change of the setup removes are not losses
WAITS = {
	"place": (0.5, "no free place", "add a place (a machine, or one more place on an existing one) in the queue settings"),
	"cpus": (0.4, "processors taken", "declare smaller --cpus needs where the measured use is lower, or add a machine"),
	"memory": (0.4, "not enough memory", "declare smaller --mem needs where the measured use is lower, or add a machine"),
	"load": (0.3, "load or processor pressure", "move the heaviest queued jobs to another machine or raise that machine's load limit"),
	"disk": (0.4, "disk space or disk pressure", "clean the full disk or move the work folders to a faster one"),
	"offline": (0.5, "machine not reachable", "find why the machine drops out, or take it out of the settings"),
}


def settings():
	"""The "daily_check" block with its defaults; a missing or invalid value falls back to the default."""
	raw = M.CONFIG.get("daily_check")
	raw = raw if isinstance(raw, dict) else {}
	limits = raw.get("thresholds") if isinstance(raw.get("thresholds"), dict) else {}

	def number(value, default):
		return value if type(value) in (int, float) and value > 0 else default

	return {"enabled": raw.get("enabled") is not False, "max": int(number(raw.get("max"), DEFAULTS["max"])),
	        "hours": float(number(limits.get("hours"), DEFAULTS["hours"])), "tokens": float(number(limits.get("tokens"), DEFAULTS["tokens"])),
	        "topic": raw.get("topic") if isinstance(raw.get("topic"), str) else "",
	        "test_history": raw.get("test_history") or "", "test_times": raw.get("test_times") or ""}


def _state_file(name):
	return os.path.join(M.STATE, name)


def _json(path):
	"""The object in the file PATH; a file which cannot be read or parsed raises."""
	with open(path, encoding="utf-8") as f:
		data = json.load(f)
	return data if isinstance(data, dict) else {}


def _lines(path):
	"""The JSON objects of the newest TAIL_BYTES of a .jsonl file; a broken line is left out. A missing file has none;
	a file which cannot be read raises."""
	try:
		with open(path, "rb") as f:
			size = os.fstat(f.fileno()).st_size
			f.seek(max(0, size - TAIL_BYTES))
			if size > TAIL_BYTES:
				f.readline()
			for line in f:
				try:
					row = json.loads(line)
				except ValueError:
					continue
				if isinstance(row, dict):
					yield row
	except FileNotFoundError:
		return


def _epoch(text):
	"""Seconds of a record time (ISO with or without Z or offset, or "YYYY-MM-DD HH:MM:SS"), 0 when it is none."""
	from datetime import datetime
	if type(text) in (int, float):
		return float(text)
	try:
		return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
	except ValueError:
		return 0.0


def _within(stamp, now):
	return now - WINDOW < stamp <= now	# the next window ends where this one starts


def _name(title):
	"""A queued job or run name without its counters, so that the same work has the same name."""
	return re.sub(r"\s*#\d+|,\s*\d+ files?\b", "", str(title or "")).strip()


def _loss(kind, obj, unit, cost, share, what, numbers, change):
	return {"key": "%s:%s" % (kind, obj), "kind": kind, "object": obj, "unit": unit, "cost": cost, "gain": cost * share,
	        "what": what, "numbers": numbers, "change": change}


# ---- the sources ------------------------------------------------------------------------------------------------------------

def _queue_jobs(now, current=None):
	"""The queued commands (no agent starts) of the window, from the queue and the rows its tidying dropped."""
	from smk.jobqueue import store
	rows = {}
	for job in list(_lines(store.path("ended.jsonl"))) + (store.load()["jobs"] if current is None else current):
		rows[(job.get("run"), job.get("id"), job.get("added_ts"))] = job
	return [j for j in rows.values() if "start" not in j and (j.get("added_ts") or 0) <= now and (j.get("ended_ts") or now) >= now - WINDOW]


def _waits_in_window(plan, job, now):
	"""The waits of JOB, cut down to the part of its waiting time which lies in the window (the sums carry no times of their own)."""
	found = plan.waits(job, now)
	total = sum(found.values())
	end = min(job.get("started_ts") or job.get("ended_ts") or now, now)
	inside = max(end - max(job.get("added_ts") or 0, now - WINDOW), 0)
	return {kind: seconds * inside / total for kind, seconds in found.items()} if total > inside else found


def _chain(title):
	"""The base name of a titled chain part."""
	match = re.fullmatch(r"(.+) (?:part|[A-Z]{1,2})\d+", title)
	return match[1] if match else None


def waits(now, conf):
	"""Job-hours the queued jobs waited, by reason and by the job they waited for."""
	from smk.jobqueue import plan, store
	from smk.session import running
	current = store.load()["jobs"]
	jobs = _queue_jobs(now, current)
	by_kind, by_job, counts = {}, {}, {}
	titles = {j.get("id"): _name(j.get("title")) for j in jobs}
	parts = {ref: _chain(title) for ref, title in titles.items()}
	# Older queue history has the title and dependencies, with no agent field.
	owners = {j.get("id"): j.get("agent") or parts.get(j.get("id")) for j in jobs}
	active = {j.get("agent") or _chain(_name(j.get("title"))) for j in current if j.get("state") in ("waiting", *store.ACTIVE)}
	ended = {e.get("agent"): bool(e.get("done") or e.get("ended") or e.get("archived"))
	         for e in running.read_procs() if e.get("kind") == "agent"}
	for job in jobs:
		job_id = job.get("id")
		causes = set()
		for kind, seconds in _waits_in_window(plan, job, now).items():
			by_kind[kind] = by_kind.get(kind, 0) + seconds
			counts[kind] = counts.get(kind, 0) + 1
			if kind == "after" and seconds > 0:
				refs = set(job.get("after") or ())
				for ref in refs:
					owner, chain = owners.get(ref), parts.get(ref)
					if (owner and owner == owners.get(job_id)) or (chain and chain == parts.get(job_id)):
						continue
					if owner and ended.get(owner) and owner not in active:
						continue
					name = titles.get(ref) or "job %s" % ref
					by_job.setdefault(name, [0, 0])
					by_job[name][0] += seconds / len(refs)
					by_job[name][1] += name not in causes
					causes.add(name)
	out = []
	for kind, seconds in by_kind.items():
		if kind in WAITS:
			share, words, change = WAITS[kind]
			out.append(_loss("wait", kind, "hours", seconds / 3600, share, "Queued jobs waited: " + words,
			                 "%.1f job-hours in %d jobs" % (seconds / 3600, counts[kind]), change))
	for name, (seconds, count) in by_job.items():
		out.append(_loss("blocked", name, "hours", seconds / 3600, 0.3, "Jobs waited for one job: " + name,
		                 "%.1f job-hours in %d waiting jobs" % (seconds / 3600, count),
		                 "split that job, or let the waiting jobs start on the part they really need"))
	return out


def idle(now, conf):
	"""Machine-hours a machine stood idle while jobs waited (metrics of the queue)."""
	from smk.jobqueue import store
	path = store.metrics_path()
	if not os.path.isfile(path):
		return []
	import sqlite3
	found = {}
	db = sqlite3.connect("file:%s?mode=ro" % path.replace("?", "%3f").replace("#", "%23"), uri=True, timeout=5)
	try:
		for machine, data in db.execute("SELECT machine, data FROM five WHERE t >= ? AND t <= ?", (now - WINDOW, now)):
			row = json.loads(data)
			if row.get("idle_waiting_s"):
				found[machine] = found.get(machine, 0) + row["idle_waiting_s"] / max(row.get("cpus") or 1, 1)
	finally:
		db.close()
	return [_loss("idle", machine, "hours", s / 3600, 0.3, "Machine %s was idle while jobs waited" % machine,
	              "%.1f machine-hours (idle processor share while the queue held waiting jobs)" % (s / 3600),
	              "see which --only, --not or places kept waiting jobs off this machine (`queue list`) and loosen them") for machine, s in found.items()]


def repeats(now, conf):
	"""Queued runs of the same command on an unchanged tree."""
	from smk.jobqueue import store
	groups = {}
	for job in _queue_jobs(now):
		command = job.get("command") or (store.command_digest(job["argv"]) if job.get("argv") else None)	# unknown command: no repeat
		if command and job.get("state") == "done" and job.get("tree_digest") and job.get("started_ts") and job.get("ended_ts"):
			groups.setdefault((job["tree_digest"], command), []).append(job["ended_ts"] - job["started_ts"])
	extra = [sum(sorted(v)[:-1]) for v in groups.values() if len(v) > 1]
	count = sum(len(v) - 1 for v in groups.values() if len(v) > 1)
	if not extra:
		return []
	return [_loss("repeat", "runs", "hours", sum(extra) / 3600, 0.9, "The same run was done again with nothing changed",
	              "%d extra runs, %.1f h" % (count, sum(extra) / 3600),
	              "reuse the earlier result when the command and the tree digest are the same")]


def slow(now, conf):
	"""Time times runs: of the queued runs by name, and of single tests when a test runner's records are named."""
	from smk.jobqueue import store
	totals = {}
	for key, rows in store.history().items():
		part = key.split("|")
		name = _name(part[1].split(":", 1)[-1]) if len(part) > 2 else _name(key)
		for row in rows if isinstance(rows, list) else []:
			if len(row) > 2 and _within(row[2], now):
				totals.setdefault(name, []).append(row[0])
	out = []
	for name, times in totals.items():
		if len(times) >= 3:
			out.append(_loss("slow-run", name, "hours", sum(times) / 3600, 0.25, "Slow queued run: " + name,
			                 "%d runs x %.0f s on average = %.1f h" % (len(times), sum(times) / len(times), sum(times) / 3600),
			                 "measure its slowest steps and share or cut the set-up it repeats"))
	history, seconds = (_json(os.path.join(M.STATE, conf[k])) if conf[k] else {} for k in ("test_history", "test_times"))
	tests = history.get("tests") if isinstance(history.get("tests"), dict) else {}
	for name, rows in tests.items():
		times = seconds.get(name)
		count = sum(1 for row in rows if _within(row[0], now))
		if count >= 3 and type(times) in (int, float):
			out.append(_loss("slow-test", name, "hours", count * times / 3600, 0.5, "Slow test: " + name,
			                 "at least %d runs x %.0f s = %.1f h" % (count, times, count * times / 3600),
			                 "make this test faster (shared set-up, no fixed waits) or run it only for the files it tests"))
	return out


def _runs(now):
	return [r for r in _lines(_state_file("agent-runs.jsonl")) if _within(_epoch(r.get("ended")), now)]


def _joint_changes(run):
	"""The number of changes that the review RUN looked at; 1 where the record holds none or something else than a number."""
	count = run.get("changes")
	return count if type(count) is int and count > 0 else 1


def agents(now, conf):
	"""Agent runs whose work was lost: they ended without a result and no follow-up went on with them. A run stopped on purpose
	(ended by the TERM signal) is none."""
	rows, failed = _runs(now), {}
	rows.sort(key=lambda r: _epoch(r.get("ended")))
	continued = {}
	for run in rows:
		if run.get("follow_up"):
			continued[(run.get("project_id"), run.get("job"))] = _epoch(run.get("ended"))
	for run in rows:
		if run.get("status") == "SUCCESS" or run.get("exit") in (143, -15):
			continue
		if continued.get((run.get("project_id"), run.get("job")), 0) > _epoch(run.get("ended")):
			continue
		failed.setdefault(run.get("provider") or "unknown", []).append(run)
	out = []
	for provider, lost in failed.items():
		if len(lost) < 3:	# one or two are an accident, not a pattern
			continue
		tokens = sum(r.get("tokens") or 0 for r in lost)
		states = {}
		for r in lost:
			states[r.get("status")] = states.get(r.get("status"), 0) + 1
		worst = ", ".join(str(r.get("job")) for r in sorted(lost, key=lambda r: -(r.get("tokens") or 0))[:3])
		out.append(_loss("failed-runs", provider, "tokens", tokens, 0.5, "Agent runs of %s ended without a result" % provider,
		                 "%d runs (%s), %s tokens (largest: %s)" % (len(lost), ", ".join("%d %s" % (n, s) for s, n in sorted(states.items())), _amount(tokens), worst),
		                 "read the logs of the largest ones (`results JOB`) and fix the common cause before the next start"))
	return out


def restarts(now, conf):
	"""Queued commands which had to be started again (a lost machine or a dead run)."""
	lost = [(j, j["ended_ts"] - j["started_ts"]) for j in _queue_jobs(now)
	        if (j.get("attempt") or 1) > 1 and j.get("started_ts") and j.get("ended_ts")]
	if not lost:
		return []
	hours = sum((j["attempt"] - 1) * run for j, run in lost) / 3600
	return [_loss("restarts", "queued jobs", "hours", hours, 0.7, "Queued jobs had to be started again",
	              "%d jobs, about %.1f h of earlier attempts (estimated with the run time of the last one)" % (len(lost), hours),
	              "find in the job logs why the attempts were lost (`queue log NUMBER`) and fix that machine")]


def _start_context():
	"""The median start context of the recorded agents, 0 when none is recorded."""
	starts = [r["base_context"] for r in _lines(_state_file("session-stats.jsonl"))
	          if type(r.get("base_context")) is int and r["base_context"] > 0 and str(r.get("kind", "")).startswith("agent")]
	return statistics.median(starts) if starts else 0


def handoffs(now, conf):
	"""Agents that ended at their context limit: the successor reads its start again."""
	from smk.agents import status_files
	from smk.session import running
	found = []
	for entry in running.read_procs():
		path = entry.get("status") or entry.get("status_file")
		if entry.get("kind") != "agent" or not path:
			continue
		path = path if os.path.isabs(path) else os.path.join(entry.get("status_base") or M.PROJECT, path)
		try:
			if _within(os.path.getmtime(path), now) and status_files.status_handoff(path):
				found.append(path)
		except OSError:
			continue
	found = sorted(set(found))
	if len(found) < 3:
		return []
	start = _start_context()
	return [_loss("handoff", "agents", "tokens", len(found) * start, 0.7, "Agents ended at their context limit",
	              "%d handoffs x %s tokens to start the successor (median start context)" % (len(found), _amount(start)),
	              "give such jobs a smaller scope (split the brief) or a larger --context-limit")]


class _Partial(OSError):
	"""A source read only a part of its records: ROWS are the losses found in that part."""

	def __init__(self, rows, why):
		super().__init__(str(why))
		self.rows = rows


def _fault_rows(now, errors=None):
	"""(review job, place) of the review findings: the ledger's, and the faults.md files of the work folders. A finding which the
	ledger has, also a rejected one, is not taken from a file again. A folder or file which cannot be read goes into ERRORS, the rest
	is read."""
	errors = [] if errors is None else errors
	from smk.upkeep import findings
	known = set()
	for row in findings.read().values():
		known.add((row.get("review"), str(row.get("place")).strip()))
		if row["state"] != "rejected" and _within(_epoch(row.get("ts")), now):
			yield row.get("review"), row.get("place")
	from smk.agents import workdirs
	folders = []
	for root in workdirs._work_roots():	# every project's, and those of jobs started before
		try:
			folders += os.scandir(root)
		except (FileNotFoundError, NotADirectoryError):
			pass
		except OSError as ex:
			errors.append(ex)
	for folder in folders:
		path = os.path.join(folder.path, "faults.md")
		try:
			if not _within(os.path.getmtime(path), now):
				continue
			with open(path, encoding="utf-8", errors="replace") as f:
				text = f.read(200000)
		except (FileNotFoundError, NotADirectoryError):
			continue
		except OSError as ex:
			errors.append(ex)
			continue
		for line in text.splitlines():
			part = [cell.strip() for cell in line.split("|")]
			if len(part) > 2 and not line.lstrip().startswith("~~"):
				# `CHANGE | kind | place | claim` of a findings file, `file:line | ...` of a review brief, else `ID | place | claim`
				place = part[2] if len(part) > 3 and part[1] in findings.KINDS else part[0] if re.search(r"\.\w{1,5}:\d+", part[0]) else part[1]
				if (folder.name, place) not in known:
					yield folder.name, place


def faults(now, conf):
	"""Files in which three or more separate reviews found faults."""
	files, per_review = {}, {}
	errors = []
	for review, place in _fault_rows(now, errors):
		match = re.search(r"([\w./-]+\.\w{1,5})\b", place or "")
		if review and match:
			name = match.group(1).strip("./")
			files.setdefault(name, {})
			files[name][review] = files[name].get(review, 0) + 1
			per_review[review] = per_review.get(review, 0) + 1
	tokens = {}
	for run in _runs(now):
		tokens[run.get("job")] = tokens.get(run.get("job"), 0) + (run.get("tokens") or 0)
	out = []
	for name, reviews in files.items():
		if len(reviews) >= 3:
			cost = sum(tokens.get(r, 0) * n / per_review[r] for r, n in reviews.items())
			out.append(_loss("faults", name, "tokens", cost, 0.5, "Reviews keep finding faults in " + name,
			                 "%d faults in %d reviews, %s review tokens spent on them" % (sum(reviews.values()), len(reviews), _amount(cost)),
			                 "add tests for the failing cases of this file (or simplify it) before the next change"))
	if errors:
		raise _Partial(out, errors[0])
	return out


def unused(now, conf):
	"""A feature that would have saved something and was not used: the batch review. The cost is only what a joint review saves:
	the start every further review of the same three hours read again."""
	from smk.upkeep import batch
	if batch.read().get("batches") or any(_joint_changes(r) > 1 for r in _runs(now)):	# also a joint review made by hand
		return []
	reviews = sorted((_epoch(r.get("ended")), str(r.get("tasks") or r.get("job"))) for r in _runs(now)
	                 if r.get("kind") == "review" and not r.get("follow_up"))
	extra, first, seen = 0, None, set()
	for stamp, work in reviews:	# several runs on one task (other models, repeats) are no separate changes
		if first is None or stamp - first > 3 * 3600:
			first, seen = stamp, set()
		elif work not in seen:
			extra += 1
		seen.add(work)
	start = _start_context()
	if extra < 4 or not start:
		return []
	return [_loss("unused", "batch review", "tokens", extra * start, 0.5, "The batch review is never used",
	              "%d of %d review runs started within 3 hours of a review of another task, each reading a start of about %s tokens" % (extra, len(reviews), _amount(start)),
	              "put changes which are ready at the same time into one review (`master.py batch add JOB`)")]


SOURCES = (waits, idle, repeats, slow, agents, restarts, handoffs, faults, unused)
KINDS = {"waits": ("wait", "blocked"), "idle": ("idle",), "repeats": ("repeat",), "slow": ("slow-run", "slow-test"),
         "agents": ("failed-runs",), "restarts": ("restarts",), "handoffs": ("handoff",), "faults": ("faults",), "unused": ("unused",)}


def measure(now, conf=None, unknown=None):
	"""(every loss found, without thresholds; notes about sources that could not be read). The kinds of loss of those sources are
	added to the set UNKNOWN."""
	conf = conf or settings()
	rows, notes, start = [], [], time.process_time()
	unknown = set() if unknown is None else unknown
	for source in SOURCES:
		if time.process_time() - start > CPU_BUDGET_S:
			notes.append("%s: skipped, the check had used its %g s of processor time" % (source.__name__, CPU_BUDGET_S))
			unknown.update(KINDS[source.__name__])
			continue
		try:
			rows += source(now, conf)
		except _Partial as ex:
			rows += ex.rows
			unknown.update(KINDS[source.__name__])
			notes.append("%s: partly computed (%s)" % (source.__name__, ex))
		except Exception as ex:	# one unreadable record never stops the others
			unknown.update(KINDS[source.__name__])
			notes.append("%s: not computed (%s)" % (source.__name__, " ".join(str(ex).split()) or type(ex).__name__))
	for row in rows:
		row["score"] = row["gain"] / conf[row["unit"]]
	rows.sort(key=lambda r: (-r["score"], r["key"]))
	return rows, notes


def pick(rows, state, now, conf):
	"""The suggestions of today: the largest expected gains whose cost reaches the threshold and which may be asked."""
	never, later, asked = state.get("never", []), state.get("later", {}), state.get("asked", {})
	busy = {r.get("key") for r in state.get("tasks", {}).values() if not r.get("result")}	# the task is open or not measured yet
	room = conf["max"] - sum(1 for at in state.get("recent", []) if 0 <= now - at < DAY)	# "max" is per day, however often asked
	chains = {}
	for row in rows:
		if row["kind"] == "blocked" and (chain := _chain(row["object"])):
			chains.setdefault(chain, []).append(row)
	combined = {}
	for parts in chains.values():
		if len(parts) > 1:
			lead = min(parts, key=lambda row: (-row["cost"], row["key"]))["key"]
			total = sum(row["cost"] for row in parts)
			combined.update((row["key"], (lead, total)) for row in parts)
	out = []
	for row in rows:
		if len(out) >= room:
			break
		key = row["key"]
		lead, total = combined.get(key, (key, 0))
		if key != lead or row["cost"] < conf[row["unit"]] or key in never or later.get(key, 0) > now or key in asked or key in busy:
			continue
		if total:
			row = dict(row, numbers="%s (%.1f job-hours across the chain)" % (row["numbers"], total))
		out.append(row)
	return out


def _amount(value):
	return "%.1f M" % (value / 1e6) if value >= 1e6 else "%d k" % round(value / 1e3) if value >= 1000 else "%d" % value


def _cost(row, key="cost"):
	return "%.1f h" % row[key] if row["unit"] == "hours" else _amount(row[key]) + " tokens"


def text(row):
	return "%s. Cost in the last 7 days: %s. Expected gain: about %s a week (estimate). Smallest change: %s. %s" % (
		row["what"], row["numbers"], _cost(row, "gain"), row["change"], CHOICES)


# ---- the state and the answers ------------------------------------------------------------------------------------------------

def _load():
	state = M._read_state_json(_state_file("daily-check.json"), dict)
	for name, kind in (("asked", dict), ("later", dict), ("never", list), ("tasks", dict), ("asking", dict), ("recent", list)):
		if not isinstance(state.get(name), kind):
			state[name] = kind()
	return state


def _save(state):
	M._write_state_json(_state_file("daily-check.json"), state)


@contextlib.contextmanager
def _round(wait):
	"""The one lock of the daily check, held around a whole round: the loop and `--run` never work side by side."""
	from smk.base import side_files
	with side_files.lock(_state_file("daily-check.json"), wait, ".round"):
		yield


def _events(kind):
	"""The "add" events of the ledger for KIND ("t" or "q")."""
	from smk.ledger import store
	return [ev for ev in store.ledger_events(False) if ev.get("kind") == kind and ev.get("event") == "add"]


def _settle(state):
	"""A round which stopped between writing a question and recording it: take the written question over, so it is not asked again."""
	if not state["asking"]:
		return
	for key, row in list(state["asking"].items()):
		asked_text, after = row.pop("text"), row.pop("after")
		number = next((int(ev["id"]) for ev in _events("q") if int(ev["id"]) > after and ev.get("text") == asked_text), None)
		if number is None:
			if row["at"] in state["recent"]:	# once: the questions of one round share their time
				state["recent"].remove(row["at"])
		else:
			state["asked"][key] = dict(row, q=number)
		del state["asking"][key]
	_save(state)


def _choice(answer):
	"""a, b or c when ANSWER is exactly one of the buttons (the letter, its whole text, or OK for the default), else None: free text
	stays with the master."""
	word = str(answer or "").strip().lower().rstrip(".!")
	if word in ("ok", "okay"):
		return "b"
	for letter, label in re.findall(r"\(([abc])\)([^()]*)", CHOICES):
		if word in (letter, "(%s)" % letter, "%s)" % letter, "(%s) %s" % (letter, label.strip())):
			return letter
	return None


def _mark(number):
	return "From the daily check, Q%d." % number


def _made_task(number):
	"""The task made for question NUMBER, else None."""
	return next((int(ev["id"]) for ev in _events("t") if ev.get("source") == "daily-check" and _mark(number) in str(ev.get("text"))), None)


def _make_task(row):
	"""The task of the accepted suggestion ROW."""
	return access.current(M._submod).t_add("%s Smallest change: %s. Measured: %s. %s" % (row["what"], row["change"], row["numbers"], _mark(row["q"])),
	                                 "Suggestion: " + row["what"], source="daily-check", question=None)


def answers(now, state):
	"""Act on the answers to open suggestions; return the lines of what was done."""
	if not state["asked"]:
		return []
	ledger = access.current(M._submod)
	from smk.ledger import replay, store
	given = replay._answer_records(store.ledger_events(False))
	latest = {str(ev.get("id")): ev for ev in given.values()}
	lines = []
	for key, row in list(state["asked"].items()):
		event = latest.get(str(row["q"]))
		choice = _choice(event.get("text")) if event and not event.get("reopened") else None
		if not choice:
			continue
		if choice == "a":
			number = _made_task(row["q"])	# made by a round which stopped before recording it
			if number is None and not event.get("handled_by"):
				number = _make_task(row)
			if number is None:
				state["later"][key] = now + LATER_S
				note = "the answer was handled already: no task made"
			else:
				state["tasks"][str(number)] = dict(row, key=key)
				note = "task T%d made" % number
		elif choice == "b":
			state["later"][key] = now + LATER_S
			note = "asked again in 14 days if the cost is still there"
		else:
			state["never"].append(key)
			note = "never suggested again"
		del state["asked"][key]
		_save(state)	# at once: a failure later never makes a second task
		if not event.get("handled_by"):
			try:
				ledger.q_handled([row["q"]], "daily check: " + note)
			except KitError as ex:	# not the master's session: the answer stays for the master to see
				note += " (answer not marked: %s)" % ex
		lines.append("Q%d: %s" % (row["q"], note))
	return lines


def measured_again(now, state, conf):
	"""A week after the task of an accepted suggestion is done, say what it really brought."""
	if not state["tasks"]:
		return []
	ledger = access.current(M._submod)
	from smk.ledger import entries
	done = {entries.t_num(e): e for e in ledger.t_load()[2]}
	lines, rows, unknown = [], None, set()
	for number, row in state["tasks"].items():
		if row.get("result") or int(number) not in done:
			continue
		if not row.get("done_at"):
			row["done_at"] = now
		if now - row["done_at"] < WINDOW:
			continue
		if rows is None:
			rows = {r["key"]: r for r in measure(now, conf, unknown)[0]}
		if row["key"].split(":", 1)[0] in unknown:	# tried again in the next round
			continue
		after = rows.get(row["key"], {}).get("cost", 0)
		row["result"] = "T%s (%s): cost before %s, in the week after %s, brought %s a week" % (
			number, row["what"], _cost(row), _cost(dict(row, cost=after)), _cost(dict(row, cost=row["cost"] - after)))
		_save(state)	# first: a stop here never posts it twice
		M.post("daily-check", row["result"], quiet=True)
		lines.append(row["result"])
	_save(state)
	return lines


def ask(row, conf):
	ledger = access.current(M._submod)
	return ledger.q_add(text(row), title="Suggestion: " + row["what"][:80], default="b", project="home",
	                    topic=conf["topic"] or None, new_topic=True if conf["topic"] else None)


def run(now=None, state=None):
	"""Measure and ask today's suggestions; return their lines. STATE is given by a caller which holds the lock of the round."""
	from smk.base import suspension
	if suspension.active():
		return []
	now = time.time() if now is None else now
	if state is None:
		with _round(30):
			state = _load()
			_settle(state)
			return run(now, state)
	conf = settings()
	rows, notes = measure(now, conf)
	found = {r["key"] for r in rows if r["cost"] >= conf[r["unit"]]}
	state["later"] = {k: v for k, v in state["later"].items() if v > now or k in found}
	lines = []
	for row in pick(rows, state, now, conf):
		record = {"what": row["what"], "change": row["change"], "numbers": row["numbers"], "unit": row["unit"], "cost": row["cost"], "at": now}
		# written down before the question: a round which stops in between finds it again (_settle)
		state["asking"][row["key"]] = dict(record, text=text(row), after=max([int(ev["id"]) for ev in _events("q")], default=0))
		state["recent"] = [at for at in state["recent"] if 0 <= now - at < DAY] + [now]
		_save(state)
		number = ask(row, conf)
		del state["asking"][row["key"]]
		state["asked"][row["key"]] = dict(record, q=number)
		state["later"].pop(row["key"], None)
		_save(state)
		lines.append("Q%d: %s (%s)" % (number, row["what"], _cost(row)))
	return lines + notes


def loop_step(now=None, owner=None):
	"""One round of the master's task loop; return one summary line or None. A failure never stops the round. OWNER: the lock the loop
	has checked; the detached loop has no session above it, so its questions and tasks are written as that session (pid and fence)."""
	from smk.base import suspension
	if suspension.active():
		return None
	kept = {k: os.environ.get(k) for k in ("SESSION_MASTER_PID", "SESSION_MASTER_FENCE_TOKEN")}
	try:
		if owner:
			os.environ.update(SESSION_MASTER_PID=str(owner["pid"]), SESSION_MASTER_FENCE_TOKEN=str(owner["fence_token"]))
		conf = settings()
		if not conf["enabled"]:
			return None
		now = time.time() if now is None else now
		with _round(0):
			state = _load()
			_settle(state)
			lines = answers(now, state)
			if not 0 <= now - float(state.get("last") or 0) < DAY:
				state["last"] = now
				_save(state)	# first: a crash is not repeated every round
				lines += measured_again(now, state, conf)
				lines += run(now, state)
	except OSError as ex:
		if type(ex).__name__ == "LockTimeout":	# another round is at work
			return None
		return "daily check failed: %s" % (" ".join(str(ex).split()) or type(ex).__name__)
	except (Exception, SystemExit) as ex:
		return "daily check failed: %s" % (" ".join(str(ex).split()) or type(ex).__name__)
	finally:
		for key, value in kept.items():
			if value is None:
				os.environ.pop(key, None)
			else:
				os.environ[key] = value
	return "daily check: " + "; ".join(lines) if lines else None


def review_share(now):
	"""One line for each of the last two weeks with reviews: single and joint ones, without follow-ups."""
	out = []
	for week, name in ((0, "last 7 days"), (1, "the 7 days before")):
		counts = [_joint_changes(r) for r in _runs(now - week * 7 * DAY)
		          if "review" in str(r.get("kind")).split(",") and not r.get("follow_up")]
		joint = [n for n in counts if n > 1]
		if counts:
			out.append("reviews, %s: %d individual, %d joint (%d changes), joint share %d %%"
			           % (name, len(counts) - len(joint), len(joint), sum(joint), round(100 * len(joint) / len(counts))))
	return out


def table(rows, state, now, conf, out):
	out("%-9s %-46s %14s %14s %6s %s" % ("kind", "object", "cost/7 days", "gain/week", "score", "status"))
	shown = {r["key"] for r in pick(rows, state, now, conf)}
	for row in rows:
		key = row["key"]
		status = ("never" if key in state["never"] else "asked Q%d" % state["asked"][key]["q"] if key in state["asked"]
		          else "later" if state["later"].get(key, 0) > now else "below threshold" if row["cost"] < conf[row["unit"]]
		          else "SUGGEST" if key in shown else "waits its turn")
		out("%-9s %-46s %14s %14s %6.2f %s" % (row["kind"], row["object"][:46], _cost(row), _cost(row, "gain"), row["score"], status))
	for row in state["tasks"].values():
		if row.get("result"):
			out(row["result"])


def cli(args, out=print):
	"""`master.py daily-check [--all] [--run]`: without --run nothing is written; --run (master only) asks today's questions now."""
	if set(args) - {"--all", "--run"}:
		out(USAGE)
		return 1
	conf, now = settings(), time.time()
	if "--run" in args:
		owner = M.master_blocks(M.session_pid())
		if owner:
			out("BLOCKED (master lock): daily-check --run is master-only. Master is %s." % owner)
			return 1
		for line in run(now) or ["no suggestion today"]:
			out(line)
		return 0
	state = _load()
	rows, notes = measure(now, conf)
	if "--all" in args:
		table(rows, state, now, conf, out)
	else:
		for row in pick(rows, state, now, conf):
			out(text(row))
		if not pick(rows, state, now, conf):
			out("no suggestion today")
	try:
		for line in review_share(now):
			out(line)
	except Exception as ex:	# as in measure()
		notes.append("review_share: not computed (%s)" % (" ".join(str(ex).split()) or type(ex).__name__))
	for note in notes:
		out("WARNING: " + note)
	return 0
