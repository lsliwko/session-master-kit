"""Metrics: token runs matched to tasks and sessions."""
import bisect
import datetime
import math
import os
import posixpath
import re

from smk.dashboard import metrics_sqlite
from smk.dashboard import shared


def _stats_fresh(row):
	"""Return fresh tokens, including rows written before the fresh field was stored."""
	return int(shared.ledger.num(row.get("fresh"))) or int(sum(shared.ledger.num(row.get(k)) for k in ("input", "cache_creation", "output")))


def _run_span(row):
	"""Return the UTC start and end of a stats row, or two None values."""
	start = shared.reporting.utc_epoch(row.get("start"))
	return (start, None if start is None else start + shared.ledger.num(row.get("duration_s")))


def _run_model(row):
	"""Return the provider and model family of a ledger or transcript row."""
	reg = metrics_sqlite._registry()
	model = str(row.get("model_id") or row.get("model") or "").strip().lower()
	provider = reg.canonical_provider(row.get("provider"))
	if provider in ("", "?"):
		provider = reg.infer_provider_from_model(model)
	model = re.sub(r"-(?:\d{4}-\d{2}-\d{2}|\d{8})$", "", model)
	if provider == "gpt":
		model = re.sub(r"^(gpt-\d+)\.\d+(?=-|$)", r"\1", model)
	return provider, reg.model_family(model) or (model if model != "?" else "")


def _transcript_key(path):
	"""Normalize path separators and transcript extensions across supported platforms."""
	if not path:
		return ""
	return re.sub(r"\.jsonl?$", "", posixpath.normpath(os.path.normcase(str(path)).replace("\\", "/")))


def _session_keys(row, stem=""):
	"""Return the stored session IDs and the transcript stem when available."""
	keys = {str(k) for k in (row.get("session"), row.get("session_id"), stem) if k}
	return keys | {re.sub(r"^rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-", "", key) for key in keys}


def _run_tasks(row, registration=None):
	"""Prefer explicit task links, then a job prefix or the first word of an agent description."""
	registration = registration or {}
	for item in (row, registration):
		tasks = shared.ledger.task_ids(item.get("tasks") or item.get("task"))
		if tasks:
			return tasks
	name = row.get("agent") or row.get("job") or registration.get("agent") or ""
	description = str(row.get("kind") or "").partition("agent:")[2]
	for text in (name, registration.get("what"), row.get("description"), description):
		prefix = re.match(r"^\s*((?:t\d+-)*t\d+)\b", str(text or ""), re.I)
		if prefix:
			return list(dict.fromkeys(map(int, re.findall(r"\d+", prefix[1]))))
	return []


def _run_links(stats_rows, ledger_rows):
	"""Index job names and host IDs by project. Run histories preserve foreground IDs across restarts."""
	reg = metrics_sqlite._registry()
	by_name, by_id, by_run, links = {}, {}, {}, {}
	for entry in shared.M.read_procs():
		if entry.get("kind") != "agent" or not entry.get("agent"):
			continue
		key = entry.get("project_id", "home")
		by_name[key, entry["agent"]] = entry
		if entry.get("run_id"):
			by_run[key, entry["run_id"]] = entry
		for aid in (entry.get("agent_id"), entry.get("session_id"), entry.get("session")):
			if aid:
				by_id[key, aid] = entry
	for filename in ("codex-runs.jsonl", "agent-runs.jsonl"):
		for run in shared.reporting.jsonl(os.path.join(shared.M.STATE, filename)):
			key, job = run.get("project_id", "home"), run.get("job")
			if job and run.get("session"):
				entry = by_run.get((key, run["run_id"])) if run.get("run_id") else by_name.get((key, job))
				by_id[key, run["session"]] = dict(entry or run, agent=job,
				                                  provider=run.get("provider") or "gpt")
	identified = {(key, entry["agent"]) for (key, _), entry in by_id.items()}
	for row in ledger_rows:
		key = row.get("project_id", "home")
		entry = by_run.get((key, row["run_id"])) if row.get("run_id") else by_name.get((key, row.get("agent")))
		links[id(row)] = dict(row, tasks=_run_tasks(row, entry), _identified=(key, row.get("agent")) in identified)
	for row in stats_rows:
		key = row.get("project_id", "home")
		kind = str(row.get("kind") or "")
		if row.get("model") in reg.synthetic_models() or not (kind.startswith("agent") or kind == "session"):
			continue
		path = _transcript_key(row.get("file") or row.get("transcript_path") or row.get("transcript"))
		ids = [row.get("agent_id"), reg.transcript_agent_id(path)]
		if kind == "session":	# a sub-agent's session field names its parent
			ids.extend(_session_keys(row, path.rsplit("/", 1)[-1]))
		name = row.get("agent") or row.get("job") or kind.partition("agent:")[2].partition(":")[0]
		entry = by_run.get((key, row["run_id"])) if row.get("run_id") else next((by_id[key, aid] for aid in ids if (key, aid) in by_id), by_name.get((key, name)))
		if entry and entry.get("provider") and row.get("provider") and reg.canonical_provider(entry["provider"]) != reg.canonical_provider(row["provider"]):
			entry = None
		tasks = _run_tasks(row, entry)
		if entry or tasks or row.get("job") or row.get("agent") or row.get("agent_id"):
			link = dict(entry or {}, agent=(entry or {}).get("agent") or name, tasks=tasks, project_id=key)
			if row.get("run_id"):
				link["run_id"] = row["run_id"]
			links[id(row)] = link
	return links


def _master_sessions(stats_rows):
	"""Protect the current master and historical parent sessions from model/time matching."""
	reg = metrics_sqlite._registry()
	lock = shared.M.read_lock() or {}
	parents = {(r.get("project_id", "home"), r.get("session")) for r in stats_rows if str(r.get("kind")).startswith("agent") and r.get("session")}
	masters = set()
	for row in stats_rows:
		if row.get("kind") != "session" or row.get("model") in reg.synthetic_models():
			continue
		keys = _session_keys(row, _transcript_key(row.get("file")).rsplit("/", 1)[-1])
		# Foreground rollouts and native stores can also contain unregistered workers.
		if (lock.get("session_id") in keys or (row.get("project_id", "home"), row.get("session")) in parents
		    or (keys and not row.get("_native") and _run_model(row)[0] != "gpt")):
			masters.add(id(row))
	return masters


def _match_token_runs(stats_rows, ledger_rows, links=None, masters=None, reasons=None):
	"""Match exact identities before time estimates. Return one job label per transcript and one transcript per ledger row.

	A dict passed as REASONS receives id(ledger row) -> match priority (see TOKEN_MATCH_REASONS) for every matched row."""
	if links is None:
		links = _run_links(stats_rows, ledger_rows)
	if masters is None:
		masters = _master_sessions(stats_rows)
	reg = metrics_sqlite._registry()
	synthetic = reg.synthetic_models()
	candidates, by_model, by_job = [], {}, {}
	for sr in stats_rows:
		kind = str(sr.get("kind") or "")
		start, end = _run_span(sr)
		if start is None or sr.get("model") in synthetic or not (kind == "session" or kind.startswith("agent")):
			continue
		path = _transcript_key(sr.get("file") or sr.get("transcript_path") or sr.get("transcript"))
		stem = path.rsplit("/", 1)[-1]
		model = _run_model(sr)
		agents = (stem, sr.get("agent_id"), reg.transcript_agent_id(path))
		link = links.get(id(sr), {})
		candidate = (sr, start, end, model, set(map(str, link.get("tasks", ()))), path, agents, _session_keys(sr, stem))
		if link.get("agent"):
			by_job.setdefault((sr.get("project_id", "home"), link["agent"]), []).append(candidate)
		candidates.append(candidate)
		by_model.setdefault(model, []).append(candidate)
	# Rows without identity or job name (the by_model pool) match only transcripts whose span passes the time tests below, and
	# never masters, native rows or non-gpt sessions: find those spans by bisection on the start.
	spans = {}
	for n, (sr, start, end, sr_model, *_rest) in enumerate(candidates):
		if not (id(sr) in masters or sr.get("_native") or (sr.get("kind") == "session" and sr_model[0] != "gpt")):
			spans.setdefault(sr_model, []).append((start, end, n))
	for sr_model, rows in spans.items():
		finite = sorted(r for r in rows if math.isfinite(r[0]) and math.isfinite(r[1]))
		loose = [n for start, end, n in rows if not (math.isfinite(start) and math.isfinite(end))]
		# 1 s more than the longest span: float rounding never drops a transcript; the loop below runs the exact tests.
		longest = max([end - start for start, end, _n in finite] + [0]) + 1
		spans[sr_model] = ([r[0] for r in finite], finite, longest, loose)

	edges = []
	for lr in ledger_rows:
		finish = shared.ledger.epoch(lr.get("time"))
		seconds = shared.ledger.num(lr.get("seconds"))
		begin = None if finish is None else finish - max(0, seconds)
		model = _run_model(lr)
		jobs = set(map(str, links[id(lr)]["tasks"]))
		path = _transcript_key(lr.get("transcript_path") or lr.get("transcript") or lr.get("file"))
		sessions = _session_keys(lr)
		agent = str(lr.get("agent_id") or "")
		legacy_task = lr.get("from_stats") and re.fullmatch(r"t\d+", agent)
		named = by_job.get((lr.get("project_id", "home"), lr.get("agent")))
		if path or sessions or agent or named:
			pool = candidates if path or sessions or agent else named
		elif finish is None or model not in spans:
			pool = ()
		else:
			starts, finite, longest, loose = spans[model]
			window = finite[bisect.bisect_left(starts, begin - 59 - longest):bisect.bisect_right(starts, finish)]
			pool = [candidates[n] for n in sorted([n for _start, end, n in window if begin <= end + 59] + loose)]
		for sr, start, end, sr_model, sr_jobs, sr_path, sr_agents, sr_sessions in pool:
			if sr.get("project_id", "home") != lr.get("project_id", "home"):
				continue
			if lr.get("run_id") and sr.get("run_id") and lr["run_id"] != sr["run_id"]:
				continue
			is_session = sr.get("kind") == "session"
			if is_session and lr.get("provider") and sr.get("provider") and model[0] != sr_model[0]:
				continue
			if path and sr_path and (path == sr_path or sr_path.endswith("/" + path) or path.endswith("/" + sr_path)):
				priority = 0
			elif agent and agent in sr_agents:
				priority = 0
			elif is_session and agent and any(reg.is_session_key(key, agent) for key in sr_sessions):
				priority = 0
			elif is_session and not agent and any(reg.is_session_key(key, sid) for key in sr_sessions for sid in sessions):
				priority = 1
			else:
				if sessions or ((path or agent) and not legacy_task):
					continue
				if named:
					if links.get(id(sr), {}).get("agent") != lr.get("agent"):
						continue
					priority = 1
				elif id(sr) in masters or sr.get("_native") or (is_session and sr_model[0] != "gpt"):
					continue
				elif links[id(lr)]["_identified"] and not legacy_task:
					continue
				elif legacy_task and agent[1:] in sr_jobs and model == sr_model and _stats_fresh(sr) == shared.ledger.num(lr.get("tokens")):
					priority = 2
				elif links.get(id(sr), {}).get("agent") and not (jobs & sr_jobs):
					continue
				# The summary stores the start rounded down to a minute.
				elif finish is None or finish < start or begin > end + 59:
					continue
				elif is_session and seconds and start > begin + 59 and end + 59 < finish:
					# A shorter rollout wholly inside the recorded job is not its foreground session.
					continue
				elif is_session and seconds and abs(finish - end) > 120:
					# Minute precision can make a short startup rollout overlap a much longer job.
					continue
				elif jobs and sr_jobs and not jobs & sr_jobs:
					continue
				elif legacy_task and agent[1:] in sr_jobs:
					priority = 2
				elif all(model) and model == sr_model:
					priority = 3 if jobs & sr_jobs else 4
				else:
					continue
			distance = abs(finish - end) if finish is not None else 0
			score = (priority, priority == 1 and not is_session, distance, abs(begin - start) if seconds and begin is not None else 0)
			edges.append((score, lr, sr))

	stats_label, ledger_matched = {}, {}
	for score, lr, sr in sorted(edges, key=lambda e: e[0]):
		if id(lr) in ledger_matched:
			continue
		label = stats_label.get(id(sr))
		if label is None:
			link = links.get(id(sr), {})
			tasks = (links[id(lr)]["tasks"] if lr.get("tasks") else link.get("tasks")) or links[id(lr)]["tasks"]
			stats_label[id(sr)] = dict(links[id(lr)], tasks=tasks)
		elif lr.get("run_id") and label.get("run_id") and lr["run_id"] != label["run_id"]:
			continue
		elif score[0] == 2 and _stats_fresh(sr) == shared.ledger.num(lr.get("tokens")):
			# Older summaries also recorded the same transcript under its task number.
			ledger_matched[id(lr)] = sr
			if reasons is not None:
				reasons[id(lr)] = 2
			continue
		elif not (lr.get("agent") and lr.get("agent") == label.get("agent")
				and (score[0] < 2 or (lr.get("run_id") and lr.get("run_id") == label.get("run_id")))):
			continue
		elif links[id(lr)]["tasks"]:
			label["tasks"] = list(dict.fromkeys(label["tasks"] + links[id(lr)]["tasks"]))
		ledger_matched[id(lr)] = sr
		if reasons is not None:
			reasons[id(lr)] = score[0]
	for sr in stats_rows:
		if id(sr) in links:
			stats_label.setdefault(id(sr), links[id(sr)])
	return stats_label, ledger_matched


TOKEN_MATCH_REASONS = {
	0: "same transcript, agent or session id",
	1: "same session or job name",
	2: "older record of the same transcript under its task number",
	3: "same model within the run time, same task",
	4: "same model within the run time",
}


def cohort_runs(stats_rows, ledger_rows, project_id):
	"""Match once across both periods. Assign each run to its start, or its receipt time for estimates."""
	stats = [r for r in stats_rows if project_id is None or r.get("project_id", "home") == project_id]
	ledger = [r for r in ledger_rows if project_id is None or r.get("project_id", "home") == project_id]
	labels, matched = _match_token_runs(stats, ledger)
	synthetic = metrics_sqlite._registry().synthetic_models()
	for row in stats:
		if row.get("model") in synthetic:
			continue
		label = labels.get(id(row), {})
		kind = label.get("job_kind") or label.get("kind") or row.get("job_kind")
		if not kind or kind == "agent":
			kind = str(row.get("kind") or "?").partition(":")[0]
		yield _run_span(row)[0], kind, _stats_fresh(row), row
	for row in ledger:
		if id(row) not in matched and row.get("tokens") is not None:
			yield shared.ledger.epoch(row.get("time")), row.get("kind") or "?", int(shared.ledger.num(row["tokens"])), None


def _token_matching(stats_rows, ledger_rows, project_id=None):
	"""The rows of PROJECT_ID (None = all projects) and their matches: (stats rows, ledger rows, links, masters, reasons, labels,
	matched). The matching ignores time windows, so callers that need several windows compute it once."""
	stats_rows = [r for r in stats_rows if project_id is None or r.get("project_id", "home") == project_id]
	ledger_rows = [r for r in ledger_rows if project_id is None or r.get("project_id", "home") == project_id]
	links = _run_links(stats_rows, ledger_rows)
	masters = _master_sessions(stats_rows)
	reasons = {}
	labels, matched = _match_token_runs(stats_rows, ledger_rows, links, masters, reasons)
	return stats_rows, ledger_rows, links, masters, reasons, labels, matched


def token_totals(stats_rows, ledger_rows, project_id=None, lo=None, hi=None, window=None, matching=None):
	"""Explain the token totals of the window [LO, HI) (epoch seconds, None = open) for PROJECT_ID (None = all projects).

	Used by the dashboard and by `report`, so both give the same numbers for the same filters.
	measured = transcripts that overlap the window, with their recorded tokens;
	estimated = token-ledger rows without a matching transcript (the number the agent reported);
	duplicates = ledger rows dropped because a transcript in the window already carries the run, grouped by the reason of the match;
	unassigned = the part of measured + estimated that no task owns (master sessions are listed apart).
	measured + estimated = total = assigned + unassigned. A ledger row matches one transcript at most; runs are never merged.
	MATCHING: a _token_matching result of the same rows and project."""
	stats_rows, ledger_rows, links, masters, reasons, labels, matched = matching or _token_matching(stats_rows, ledger_rows, project_id)
	synthetic = metrics_sqlite._registry().synthetic_models()
	out = {"measured": {"tokens": 0, "runs": 0}, "estimated": {"tokens": 0, "rows": 0},
	       "duplicates": {"tokens": 0, "rows": 0, "reasons": {}}, "unassigned": {"tokens": 0, "runs": 0, "master_tokens": 0},
	       "assigned": {"tokens": 0}, "total": 0}
	in_window = set()
	for row in stats_rows:
		if row.get("model") in synthetic:
			continue
		measured = row.get("_native") or row.get("_request_windows")
		if measured and window in measured:
			if not measured[window]["sessions"]:
				continue
			tokens = int(measured[window]["fresh"])
		else:
			start, end = _run_span(row)
			if start is None or (hi is not None and start >= hi) or (lo is not None and end < lo):
				continue
			tokens = _stats_fresh(row)
		in_window.add(id(row))
		out["measured"]["tokens"] += tokens
		out["measured"]["runs"] += 1
		if (labels.get(id(row)) or {}).get("tasks"):
			out["assigned"]["tokens"] += tokens
		else:
			out["unassigned"]["tokens"] += tokens
			out["unassigned"]["runs"] += 1
			if id(row) in masters:
				out["unassigned"]["master_tokens"] += tokens
	for row in ledger_rows:
		ts = shared.ledger.epoch(row.get("time"))
		if ts is None or (lo is not None and ts < lo) or (hi is not None and ts >= hi):
			continue
		tokens = int(shared.ledger.num(row.get("tokens")))
		if id(row) in matched and id(matched[id(row)]) in in_window:
			bucket = out["duplicates"]
			bucket["tokens"] += tokens
			bucket["rows"] += 1
			reason = out["duplicates"]["reasons"].setdefault(TOKEN_MATCH_REASONS.get(reasons.get(id(row)), "matched"), {"rows": 0, "tokens": 0})
			reason["rows"] += 1
			reason["tokens"] += tokens
			continue
		out["estimated"]["tokens"] += tokens
		out["estimated"]["rows"] += 1
		if links[id(row)]["tasks"]:
			out["assigned"]["tokens"] += tokens
		else:
			out["unassigned"]["tokens"] += tokens
			out["unassigned"]["runs"] += 1
	out["total"] = out["measured"]["tokens"] + out["estimated"]["tokens"]
	return out


def token_totals_lines(totals):
	"""Short text lines of a token_totals result (command line)."""
	fmt = lambda n: format(int(n), ",")
	m, e, d, u = totals["measured"], totals["estimated"], totals["duplicates"], totals["unassigned"]
	lines = [f"token totals: {fmt(totals['total'])} = measured {fmt(m['tokens'])} ({m['runs']} transcripts) + estimated {fmt(e['tokens'])} ({e['rows']} ledger rows without a transcript)",
	         f"  assigned to tasks {fmt(totals['assigned']['tokens'])}, unassigned {fmt(u['tokens'])} ({u['runs']} runs"
	         + (f", {fmt(u['master_tokens'])} of it master sessions" if u["master_tokens"] else "") + ")"]
	if d["rows"]:
		lines.append(f"  not counted again: {d['rows']} ledger rows ({fmt(d['tokens'])} tokens) already in a transcript")
		for text, r in sorted(d["reasons"].items()):
			lines.append(f"    {r['rows']} x {text} ({fmt(r['tokens'])})")
	return lines


def _task_events_with_run_tokens(events, ledger_rows, ledger_matched, stats_rows, labels, links, window=None):
	"""Replace task charges for linked jobs once per transcript, preserving timing and standalone entries."""
	result = list(events)
	charges, task_links, unnamed = {}, {}, {}
	for i, event in enumerate(events):
		if event.get("kind") != "t" or event.get("event") != "tokens" or event.get("correction"):
			continue
		if not event.get("agent"):
			key = (event.get("project_id", "home"), str(event.get("id")), int(shared.ledger.num(event.get("tokens"))))
			unnamed.setdefault(key, []).append(i)
		else:
			key = (event.get("project_id", "home"), str(event["agent"]).partition(" handoff ")[0], event.get("run_id"), str(event.get("id")))
			charges.setdefault(key, []).append(i)
			if key[3].isdigit():
				task_links.setdefault(key[:3], {})[int(key[3])] = None
	runs = [(r, labels[id(r)]) for r in stats_rows if id(r) in labels]
	runs.extend((None, links[id(r)]) for r in ledger_rows if id(r) not in ledger_matched and r.get("tokens") is not None)
	for sr, label in runs:
		name, project = label.get("agent") or "", label.get("project_id", "home")
		run_id = label.get("run_id")
		tasks = label.get("tasks") or task_links.get((project, name, run_id)) or task_links.get((project, name, None))
		if not tasks:
			continue
		if sr is None:
			start = end = shared.ledger.epoch(label.get("time"))
			total = int(shared.ledger.num(label.get("tokens")))
			usd, names = None, []
		else:
			start, end = _run_span(sr)
			total = _stats_fresh(sr)
			usd = metrics_sqlite._registry().estimate_usd(sr, shared.M.CONFIG.get("pricing"))
			names = metrics_sqlite._registry().unpriced(sr, shared.M.CONFIG.get("pricing"))
			measured = sr.get("_native") or sr.get("_request_windows")
			if measured and window:
				part = measured[window[2]]
				total, usd, names = part["fresh"], part["est_usd"], part.get("unpriced", [])
		if start is None:
			continue
		share, remainder = divmod(total, len(tasks))
		output_share, extra_output = divmod(int(shared.ledger.num((sr or {}).get("output"))), len(tasks))
		for n, task in enumerate(tasks):
			amount = share + (0 if n else remainder)
			indices = charges.pop((project, name, run_id, str(task)), ())
			if not indices:
				indices = charges.pop((project, name, None, str(task)), ())
			if not indices and re.search(r"-\d{8}$", name):
				indices = charges.pop((project, name[:-9], None, str(task)), ())
			if not indices and amount:
				# Older task events can lack the job name. Consume only one equal charge during the run.
				pool = unnamed.get((project, str(task), amount), ())
				for i in pool:
					if start - 59 <= (shared.ledger.epoch(events[i].get("ts")) or 0) <= end + 59:
						indices = [i]
						pool.remove(i)
						break
			for i in indices:
				result[i] = dict(events[i], tokens=0, _run_replaced=True)
			if window and not (sr and (sr.get("_native") or sr.get("_request_windows"))) and (
					start >= window[1] or end < window[0]):
				continue
			stamp = max(start, window[0] + 1) if window else start
			event = dict(kind="t", event="tokens", id=task, project_id=project, agent=name,
			             model=(sr or {}).get("model") or label.get("model_id") or label.get("model"),
			             agent_kind=label.get("job_kind") or label.get("kind"), tokens=amount,
				             _run_source="ledger" if sr is None else "measured",
			             ts=datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).isoformat(timespec="seconds"))
			if usd is not None:
				event["_run_usd"] = usd / len(tasks)
				metrics_sqlite._registry().mark_unpriced(event, names, "_run_unpriced")
				event["_run_output"] = output_share + (0 if n else extra_output)
			result.append(event)
	return result


def _task_events_with_run_seconds(events):
	"""Use per-invocation durations when a foreground run has a timestamped completion receipt."""
	runs = {}
	for filename in ("codex-runs.jsonl", "agent-runs.jsonl"):
		for row in shared.reporting.jsonl(os.path.join(shared.M.STATE, filename)):
			end = shared.ledger.epoch(row.get("ended"))
			if end is not None and row.get("job") and row.get("seconds") is not None:
				runs.setdefault((row.get("project_id", "home"), row["job"]), []).append((end, row["seconds"]))
	used = {}
	spans = {}
	result = []
	for ev in events:
		if ev.get("kind") == "t" and ev.get("event") == "tokens" and ev.get("seconds") is not None and not ev.get("correction"):
			key = (ev.get("project_id", "home"), ev.get("agent"))
			end = shared.ledger.epoch(ev.get("ts"))
			matches = [(stamp, sec) for stamp, sec in runs.get(key, ()) if end is not None and abs(end - stamp) < 180]
			if matches:
				stamp, sec = min(matches, key=lambda r: abs(end - r[0]))
				run = (*key, stamp, sec)
				tasks = used.setdefault(run, set())
				if ev["id"] not in tasks:
					split = int(ev.get("split") or 1)
					seconds = round(shared.ledger.num(sec))
					share, remainder = divmod(seconds, split)
					finish = end if stamp <= end < stamp + 60 else stamp
					ev = dict(ev, seconds=share + (0 if tasks else remainder), total_seconds=seconds,
					          ts=datetime.datetime.fromtimestamp(finish, datetime.timezone.utc).isoformat(timespec="seconds"))
					tasks.add(ev["id"])
					spans.setdefault((*key, ev["id"]), []).append((stamp, split))
				else:
					ev = dict(ev, seconds=0)
		result.append(ev)
	for (project, job, task), matched in spans.items():
		first, last = min(matched), max(matched)
		if first[1] != last[1]:
			continue
		for stamp, sec in runs[project, job]:
			if first[0] < stamp < last[0]:
				tasks = used.setdefault((project, job, stamp, sec), set())
				if task in tasks:
					continue
				seconds = round(shared.ledger.num(sec))
				share, remainder = divmod(seconds, first[1])
				result.append(dict(kind="t", event="tokens", id=task, project_id=project, agent=job,
				                   seconds=share + (0 if tasks else remainder), total_seconds=seconds,
				                   ts=datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).isoformat(timespec="seconds")))
				tasks.add(task)
	return result
