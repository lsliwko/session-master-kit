"""Metrics: usage windows (24 h, 7 d, 30 d) per provider and model."""
import datetime
import os
import time

from smk.dashboard import metrics_runs
from smk.dashboard import metrics_sqlite
from smk.dashboard import shared


def _with_request_windows(stats_rows, request_windows, now=None):
	"""Pair request timestamps with their transcript summaries and include newly discovered transcripts."""
	by_stem = {}
	for path in request_windows:
		by_stem.setdefault(os.path.basename(path), []).append(path)
	result, claimed = [], set()
	now = time.time() if now is None else now
	for row in stats_rows:
		p = row.get("file")
		path = os.path.abspath(p) if p else ""
		if p and path not in request_windows:
			candidates = by_stem.get(os.path.basename(p), ())
			if not os.path.isabs(p) and len(candidates) == 1 and candidates[0].endswith(os.sep + os.path.normpath(p)):
				path = candidates[0]
		if path in request_windows:
			if path not in claimed:
				result.append(dict(row, _request_windows=request_windows[path]["_request_windows"]))
				claimed.add(path)
		else:
			start = metrics_runs._run_span(row)[0]
			measured = {}
			for window, duration in (("24h", 86400), ("7d", 7 * 86400)):
				present = start is not None and now - duration <= start <= now
				measured[window] = dict(
					fresh=metrics_runs._stats_fresh(row) if present else 0, total_in=int(shared.ledger.num(row.get("total_in"))) if present else 0,
					est_usd=metrics_sqlite._registry().estimate_usd(row, shared.M.CONFIG.get("pricing")) if present else 0.0, sessions=int(present))
				if present:
					shared.P.mark_unpriced(measured[window], shared.P.unpriced(row, shared.M.CONFIG.get("pricing")))
			result.append(dict(row, _request_windows=measured))
	result.extend(row for path, row in request_windows.items() if path not in claimed)
	return result


def _take_excess(values, own, total):
	"""Take what the category VALUES have above TOTAL off their OWN parts, in proportion to them."""
	whole = sum(own.values())
	excess = min(int(sum(values.values())) - int(total), whole)
	if excess <= 0:
		return
	cuts = {g: excess * n // whole for g, n in own.items()}
	for g in sorted(own, key=own.get, reverse=True)[:excess - sum(cuts.values())]:	# the rounded-off rest
		cuts[g] += 1
	for g, cut in cuts.items():
		values[g] -= cut


def _collect_window_breakdowns(stats_rows, project_id=None, ledger_rows=None, events=None, now=None):
	"""Build daily (24h) and weekly (7d) token usage splits by task group (category) and agent."""
	now = time.time() if now is None else now
	day_lo, week_lo, hi = now - 86400, now - 7 * 86400, now + 60

	if ledger_rows is None:
		ledger_rows = list(shared.reporting.jsonl(shared.M.LEDGER))
	if project_id:
		ledger_rows = [r for r in ledger_rows if r.get("project_id") == project_id]
	matching = metrics_runs._token_matching(stats_rows, ledger_rows, project_id)
	if project_id is None:	# token_totals matches the same rows
		links, masters, stats_label, ledger_matched = matching[2], matching[3], matching[5], matching[6]
	else:
		links = metrics_runs._run_links(stats_rows, ledger_rows)
		masters = metrics_runs._master_sessions(stats_rows)
		stats_label, ledger_matched = metrics_runs._match_token_runs(stats_rows, ledger_rows, links, masters)
	evs = events if events is not None else (shared.ledger.ledger_events(False) if os.path.exists(shared.ledger.ledger_path()) else [])
	if project_id:
		evs = [r for r in evs if r.get("project_id", "home") == project_id]
	transcripts = [r for r in stats_rows if not (r.get("_native") or r.get("_request_windows"))]
	providers = {}

	def provider_usage(provider, window, tokens, usd, sessions, unpriced=()):
		"""Accumulate the same measured usage for the Providers panel and local budgets."""
		if not provider or provider == "?":
			return
		values = providers.setdefault(provider, {})
		for key, amount in (("tokens_" + window, tokens), ("usd_" + window, usd)):
			values[key] = values.get(key, 0) + amount
		shared.P.mark_unpriced(values, unpriced, "unpriced_" + window)
		if window == "7d":
			values["sessions_7d"] = values.get("sessions_7d", 0) + sessions

	own_charges = {}	# window -> category -> tokens charged to tasks without a measured run behind them

	def breakdown(lo, window):
		"""Credit named jobs first, then master sessions up to the remaining measured usage."""
		events = metrics_runs._task_events_with_run_tokens(evs, ledger_rows, ledger_matched, stats_rows, stats_label, links, (lo, hi, window))
		sec, _, totals = shared.M.report_data(lo, hi, overlap=True, events=events, stats_rows=transcripts,
		                                        own=own_charges.setdefault(window, {}))
		split = sec["provider"]
		for provider, tokens in split["tokens"].items():
			provider_usage(provider, window, tokens, split["usd"].get(provider, 0.0), split["count"].get(provider, 0),
			               split.get("unpriced", {}).get(provider))
		master_tokens, master_usd, master_unpriced = 0, 0.0, []
		for row in stats_rows:
			measured = row.get("_native") or row.get("_request_windows")
			if measured:
				part = measured[window]
				for field, key in (("fresh", "fresh"), ("in", "total_in"), ("est_usd", "est_usd")):
					totals[field] += part[key]
				kind = "reviews" if row.get("kind") == "review" else ("sessions" if row.get("kind") == "session" else "agents")
				totals[kind] += part["sessions"]
				tokens, usd = part["fresh"], part["est_usd"]
				names = part.get("unpriced", [])
				shared.P.mark_unpriced(totals, names)
				provider_usage(row.get("provider") or metrics_sqlite._registry().DEFAULT_PROVIDER, window, tokens, usd, part["sessions"], names)
			else:
				if row.get("kind") != "session":
					continue
				start, end = metrics_runs._run_span(row)
				if start is None or start >= hi or end < lo:
					continue
				tokens, usd = metrics_runs._stats_fresh(row), metrics_sqlite._registry().estimate_usd(row, shared.M.CONFIG.get("pricing"))
				names = shared.P.unpriced(row, shared.M.CONFIG.get("pricing"))
			if id(row) in masters and id(row) not in stats_label:
				master_tokens += tokens
				master_usd += usd
				master_unpriced += names
		shared.P.mark_unpriced(sec["category"].setdefault("unpriced", {}), master_unpriced, "master")
		return sec, totals, master_tokens, master_usd

	sec_day, ov_day, day_master, day_cost = breakdown(day_lo, "24h")
	sec_week, ov_week, week_master, week_cost = breakdown(week_lo, "7d")
	ledger_fallback = []
	for row in ledger_rows:
		ts = shared.ledger.epoch(row.get("time"))
		if id(row) in ledger_matched or ts is None or ts >= hi:
			continue
		tokens = int(shared.ledger.num(row.get("tokens")))
		model = row.get("model_id") or row.get("model")
		provider = metrics_sqlite._registry().canonical_provider(row.get("provider"))
		if provider in ("", "?"):
			provider = metrics_sqlite._registry().infer_provider_from_model(model) or "unknown"
		cost = metrics_sqlite._registry().estimate_usd({"model": model, "input": tokens, "time": row.get("time")}, shared.M.CONFIG.get("pricing"))
		names = shared.P.unpriced({"model": model, "provider": provider, "input": tokens}, shared.M.CONFIG.get("pricing"))
		if tokens and week_lo <= ts <= now:
			ledger_fallback.append(dict(start=datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(),
			                            model=model, provider=provider or "unknown", input=tokens, requests=0,
			                            project_id=row.get("project_id", "home")))
		for lo, totals, window in ((day_lo, ov_day, "24h"), (week_lo, ov_week, "7d")):
			if lo <= ts <= now:
				totals["fresh"] += tokens
				totals["agents"] += 1
				totals["est_usd"] += cost
				shared.P.mark_unpriced(totals, names)
				provider_usage(provider, window, tokens, cost, 0, names)

	for section, totals, tokens, usd in ((sec_day, ov_day, day_master, day_cost), (sec_week, ov_week, week_master, week_cost)):
		for field, amount, limit in (("tokens", tokens, totals["fresh"]), ("usd", usd, totals["est_usd"])):
			values = section["category"][field]
			if amount:
				values["master"] = values.get("master", 0) + min(amount, max(0, limit - sum(values.values())))

	# A task charge without a usage record counts only up to the measured usage of the window (with no usage at all: as charged).
	for window, section, totals in (("24h", sec_day, ov_day), ("7d", sec_week, ov_week)):
		if totals["fresh"]:
			_take_excess(section["category"]["tokens"], own_charges[window], totals["fresh"])

	# Task counts per group (category) from ledger.jsonl so active/done groups always appear
	group_counts = {}
	try:
		facts = shared.ledger.task_facts(evs)
		open_ids = set()
		done_ids = set()
		for e in evs:
			if e.get("kind") != "t":
				continue
			try:
				tid = int(e["id"])
			except Exception:
				continue
			ev = e.get("event")
			if ev in ("add", "reopen"):
				open_ids.add(tid)
				done_ids.discard(tid)
			elif ev == "done":
				done_ids.add(tid)
				open_ids.discard(tid)
		titles = {int(e["id"]): e.get("title", "") for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
		for tid in open_ids | done_ids:
			cat = (facts.get(tid) or {}).get("category") or shared.M.infer_category([], titles.get(tid, "")) or "uncategorized"
			gc = group_counts.setdefault(cat, {"open": 0, "done": 0})
			if tid in open_ids:
				gc["open"] += 1
			else:
				gc["done"] += 1
	except Exception:
		pass

	all_groups = set(group_counts) | set(sec_day["category"]["tokens"]) | set(sec_week["category"]["tokens"]) \
		| set(sec_day["category"]["usd"]) | set(sec_week["category"]["usd"])
	by_task_group = []
	for g in all_groups:
		gc = group_counts.get(g, {"open": 0, "done": 0})
		by_task_group.append({
			"group": g,
			"open": gc["open"],
			"done": gc["done"],
			"daily_tokens": int(sec_day["category"]["tokens"].get(g, 0)),
			"weekly_tokens": int(sec_week["category"]["tokens"].get(g, 0)),
			"daily_usd": round(float(sec_day["category"]["usd"].get(g, 0.0)), 2),
			"weekly_usd": round(float(sec_week["category"]["usd"].get(g, 0.0)), 2),
		})
		for prefix, section in (("daily", sec_day), ("weekly", sec_week)):
			shared.P.mark_unpriced(by_task_group[-1], section["category"].get("unpriced", {}).get(g), prefix + "_unpriced")
	by_task_group.sort(key=lambda r: (-r["weekly_tokens"], -r["daily_tokens"], -(r["open"] + r["done"]), r["group"]))
	rest = {k: max(0, tot - sum(r[k] for r in by_task_group)) for k, tot in (
		("daily_tokens", int(ov_day.get("fresh", 0))), ("weekly_tokens", int(ov_week.get("fresh", 0))))}
	rest.update({k: round(max(0.0, tot - sum(r[k] for r in by_task_group)), 2) for k, tot in (
		("daily_usd", float(ov_day.get("est_usd", 0.0))), ("weekly_usd", float(ov_week.get("est_usd", 0.0))))})
	for prefix, totals in (("daily", ov_day), ("weekly", ov_week)):	# models no group row names
		named = {n for r in by_task_group for n in r.get(prefix + "_unpriced", ())}
		shared.P.mark_unpriced(rest, set(totals.get("unpriced", ())) - named, prefix + "_unpriced")
	if any(rest.values()):	# usage not tied to a task: the rows add up to the window totals
		by_task_group.append({"group": "unattributed", "open": 0, "done": 0, **rest})

	spans = {}	# id(stats row) -> (start, end) epochs, parsed once

	def _run_overlaps(r, lo, hi):
		"""True when the stats row's run [start, start + duration_s] overlaps the window [lo, hi): its whole totals count in that window."""
		measured = r.get("_native") or r.get("_request_windows")
		if measured:
			return bool(measured["24h" if lo == day_lo else "7d"]["sessions"])
		span = spans.get(id(r))
		if span is None:
			span = spans[id(r)] = metrics_runs._run_span(r)
		return span[0] is not None and span[0] < hi and span[1] >= lo

	# Agent split: combine sub-agent token-ledger.jsonl runs + session-stats.jsonl sessions/agents
	agents_map = {}

	def _agent_row(agent_key, model_name, effort, source):
		"""Return the accumulator row for one (agent label, model) pair and retain any recorded effort."""
		key = (agent_key, model_name or "", source.get("project_id", "home"))
		row = agents_map.setdefault(key, {
			"agent": agent_key, "project_id": key[2],
			"model": model_name or "",
			"daily_tokens": 0,
			"weekly_tokens": 0,
			"daily_runs": 0,
			"weekly_runs": 0,
			"efforts": set(),
		})
		if isinstance(effort, str) and effort:
			row["efforts"].add(effort)
		return row

	for r in ledger_rows:
		ts = shared.ledger.epoch(r.get("time"))
		if ts is None or ts < week_lo or ts >= hi:
			continue
		if id(r) in ledger_matched:
			continue
		name = r.get("kind") if r.get("kind") not in (None, "", "?") else (r.get("agent") or "agent")
		model = r.get("model_id") or r.get("model") or ""
		tok = int(shared.ledger.num(r.get("tokens")))
		row = _agent_row(name, model, r.get("effort"), r)
		row["weekly_tokens"] += tok
		row["weekly_runs"] += 1
		if ts >= day_lo:
			row["daily_tokens"] += tok
			row["daily_runs"] += 1

	for r in stats_rows:
		if not _run_overlaps(r, week_lo, hi):
			continue
		lr = stats_label.get(id(r))
		measured = r.get("_native") or r.get("_request_windows")
		fresh = measured["7d"]["fresh"] if measured else metrics_runs._stats_fresh(r)
		daily = measured["24h"]["fresh"] if measured else fresh
		if lr is not None:
			name = lr.get("agent") or lr.get("kind") or "agent"
			row = _agent_row(name, r.get("model") or lr.get("model_id") or lr.get("model") or "",
			                 r.get("effort") or r.get("reasoning_effort") or lr.get("effort"), lr)
			row["weekly_tokens"] += fresh
			row["weekly_runs"] += 1
			if r.get("kind") == "session":
				ov_week["sessions"] -= 1
				ov_week["agents"] += 1
			if _run_overlaps(r, day_lo, hi):
				row["daily_tokens"] += daily
				row["daily_runs"] += 1
				if r.get("kind") == "session":
					ov_day["sessions"] -= 1
					ov_day["agents"] += 1
			continue
		prov = r.get("provider") or metrics_sqlite._registry().DEFAULT_PROVIDER
		kind = r.get("kind") or "session"
		model = r.get("model") or ""
		if model in metrics_sqlite._registry().synthetic_models():	# API error / interrupted turn: not a model request
			continue
		kind_short = metrics_sqlite._registry().MODEL_SUFFIX_RE.sub("", str(kind))
		label = f"{prov} ({kind_short})"
		row = _agent_row(label, model, r.get("effort") or r.get("reasoning_effort"), r)
		row["weekly_tokens"] += fresh
		row["weekly_runs"] += 1
		if _run_overlaps(r, day_lo, hi):
			row["daily_tokens"] += daily
			row["daily_runs"] += 1

	over_window = {k: max(0, sum(r[k] for r in agents_map.values()) - int((ov_day if k == "daily_tokens" else ov_week).get("fresh", 0))) for k in ("daily_tokens", "weekly_tokens")}

	# One model, one row: fold the short aliases (opus/sonnet/haiku) into the full model id seen for that family.
	full_ids = {}
	for r in agents_map.values():
		fam = metrics_sqlite._registry().model_family(r["model"])
		if fam and r["model"] != fam and (fam not in full_ids or r["weekly_tokens"] > full_ids[fam][1]):
			full_ids[fam] = (r["model"], r["weekly_tokens"])
	merged = {}
	for r in agents_map.values():
		model = full_ids[r["model"]][0] if r["model"] in full_ids else r["model"]
		row = merged.setdefault((r["project_id"], r["agent"], model), {**r, "model": model, "daily_tokens": 0, "weekly_tokens": 0, "daily_runs": 0, "weekly_runs": 0, "efforts": set()})
		row["efforts"].update(r["efforts"])
		for k in ("daily_tokens", "weekly_tokens", "daily_runs", "weekly_runs"):
			row[k] += r[k]
	ranked = sorted(merged.values(), key=lambda r: (-r["weekly_tokens"], -r["daily_tokens"], r["agent"]))
	by_agent = ranked if getattr(shared.M, "PROJECTS", None) else ranked[:50]
	for row in by_agent:
		efforts = sorted(row.pop("efforts"))
		if efforts:
			row["efforts"] = efforts
	if len(by_agent) < len(ranked):	# the cut rows stay visible so the table adds up to the window totals
		by_agent.append({"agent": f"other ({len(ranked) - 50} more)", "model": "", **{k: sum(r[k] for r in ranked[50:]) for k in ("daily_tokens", "weekly_tokens", "daily_runs", "weekly_runs")}})

	result = {
		"windows": {
			"daily": {
				"fresh": int(ov_day.get("fresh", 0)),
				"total_in": int(ov_day.get("in", 0)),
				"est_usd": round(float(ov_day.get("est_usd", 0.0)), 2),
				"sessions": int(ov_day.get("sessions", 0)),
				"agents": int(ov_day.get("agents", 0)),
			},
			"weekly": {
				"fresh": int(ov_week.get("fresh", 0)),
				"total_in": int(ov_week.get("in", 0)),
				"est_usd": round(float(ov_week.get("est_usd", 0.0)), 2),
				"sessions": int(ov_week.get("sessions", 0)),
				"agents": int(ov_week.get("agents", 0)),
			},
		},
		"by_task_group": by_task_group,
		"by_provider": providers,
		"ledger_fallback": ledger_fallback,
		"by_agent": by_agent,
		"by_agent_over_window": {"daily": over_window["daily_tokens"], "weekly": over_window["weekly_tokens"]},
		"token_totals": {"daily": metrics_runs.token_totals(stats_rows, ledger_rows, project_id, day_lo, hi, "24h", matching),
		                 "weekly": metrics_runs.token_totals(stats_rows, ledger_rows, project_id, week_lo, hi, "7d", matching)},
	}
	for name, totals in (("daily", ov_day), ("weekly", ov_week)):
		shared.P.mark_unpriced(result["windows"][name], totals.get("unpriced"))
	return result
