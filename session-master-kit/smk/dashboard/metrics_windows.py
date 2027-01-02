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


def _collect_window_breakdowns(stats_rows, project_id=None, ledger_rows=None, now=None, work_for=None):
	"""Build the daily (24h) and weekly (7d) usage windows, the usage per provider and the ledger rows the charts add."""
	now = time.time() if now is None else now
	day_lo, week_lo, hi = now - 86400, now - 7 * 86400, now + 60

	if ledger_rows is None:
		ledger_rows = list(shared.reporting.jsonl(shared.M.LEDGER))
	if project_id:
		ledger_rows = [r for r in ledger_rows if r.get("project_id") == project_id]
	links = metrics_runs._run_links(stats_rows, ledger_rows)
	masters = metrics_runs._master_sessions(stats_rows)
	stats_label, ledger_matched = metrics_runs._match_token_runs(stats_rows, ledger_rows, links, masters)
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

	def breakdown(lo, window):
		"""The usage per provider and the totals of one window."""
		# No task events: only the provider split and the totals are used, and both come from the transcripts.
		sec, _, totals = shared.M.report_data(lo, hi, overlap=True, events=[], stats_rows=transcripts, providers_only=True)
		split = sec["provider"]
		for provider, tokens in split["tokens"].items():
			provider_usage(provider, window, tokens, split["usd"].get(provider, 0.0), split["count"].get(provider, 0),
			               split.get("unpriced", {}).get(provider))
		for row in stats_rows:
			measured = row.get("_native") or row.get("_request_windows")
			if measured:
				part = measured[window]
				for field, key in (("fresh", "fresh"), ("in", "total_in"), ("est_usd", "est_usd")):
					totals[field] += part[key]
				kind = "reviews" if row.get("kind") == "review" else ("sessions" if row.get("kind") == "session" else "agents")
				totals[kind] += part["sessions"]
				names = part.get("unpriced", [])
				shared.P.mark_unpriced(totals, names)
				provider_usage(row.get("provider") or metrics_sqlite._registry().DEFAULT_PROVIDER, window, part["fresh"], part["est_usd"], part["sessions"], names)
		return totals

	ov_day = breakdown(day_lo, "24h")
	ov_week = breakdown(week_lo, "7d")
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
			                            project_id=row.get("project_id", "home"), work=work_for(row) if work_for else "unknown"))
		for lo, totals, window in ((day_lo, ov_day, "24h"), (week_lo, ov_week, "7d")):
			if lo <= ts <= now:
				totals["fresh"] += tokens
				totals["agents"] += 1
				totals["est_usd"] += cost
				shared.P.mark_unpriced(totals, names)
				provider_usage(provider, window, tokens, cost, 0, names)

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

	# A session that a ledger row names counts as an agent run.
	for r in stats_rows:
		if id(r) not in stats_label or r.get("kind") != "session" or not _run_overlaps(r, week_lo, hi):
			continue
		for lo, totals in ((week_lo, ov_week), (day_lo, ov_day)):
			if _run_overlaps(r, lo, hi):
				totals["sessions"] -= 1
				totals["agents"] += 1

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
		"by_provider": providers,
		"ledger_fallback": ledger_fallback,
	}
	for name, totals in (("daily", ov_day), ("weekly", ov_week)):
		shared.P.mark_unpriced(result["windows"][name], totals.get("unpriced"))
	return result
