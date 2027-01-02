"""Metrics: per-project usage and the hourly / 15-minute token chart."""
import os
import time

from smk.base import once
from smk.base import timefmt
from smk.dashboard import metrics_runs
from smk.dashboard import metrics_sqlite
from smk.dashboard import metrics_usage_rows
from smk.dashboard import metrics_windows
from smk.dashboard import shared
from smk.usage import session_roles


def _project_usage(stats_rows, usage_events):
	"""_split_usage(), once for the same inputs within one collection (each project view asks for it)."""
	return once.shared(("project-usage", id(stats_rows), id(usage_events)), lambda: _split_usage(stats_rows, usage_events))


def _split_usage(stats_rows, usage_events):
	"""Partition inputs before aggregation. Only the combined view uses the unlinked partition."""
	events = shared.ledger.ledger_events(False) if os.path.exists(shared.ledger.ledger_path()) else []
	tasks = {str(e.get("id")): e.get("project_id") for e in events if e.get("kind") == "t"}
	registry = shared.M.PROJECTS
	jobs, ids = {}, {}

	def unique(table, key, owner):
		"""Remember conflicts instead of picking the last project to use a name."""
		if key and owner:
			if table.setdefault(key, owner) != owner:
				table[key] = None

	def identities(row):
		"""Child transcripts inherit the parent session field, so only use their own IDs."""
		path = metrics_runs._transcript_key(row.get("file") or row.get("transcript_path") or row.get("transcript"))
		keys = {row.get("agent_id"), row.get("run_id"), metrics_sqlite._registry().transcript_agent_id(path)}
		if not str(row.get("kind")).startswith("agent:") and row.get("kind") != "agent":
			keys.update(metrics_runs._session_keys(row, path.rsplit("/", 1)[-1]))
		return keys - {None, ""}

	def resolve(row):
		"""Use the recorded owner, a unique host/job link, a task link or the working directory."""
		if row.get("project_id"):
			return row["project_id"]
		known = {ids[k] for k in identities(row) if k in ids}
		if known:
			return next(iter(known)) if len(known) == 1 else None
		name = row.get("agent") or row.get("job") or str(row.get("kind")).partition("agent:")[2].partition(":")[0]
		owners = {tasks[str(n)] for n in metrics_runs._run_tasks(row) if str(n) in tasks}
		if owners:
			return next(iter(owners)) if len(owners) == 1 else None
		cwd = row.get("cwd")
		return jobs.get(name) or (registry.of(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None)

	ledger = shared.reporting.jsonl(shared.M.LEDGER)
	procs = metrics_sqlite._registry().PC.state_files().read_json(os.path.join(shared.M.STATE, "procs.json"), default=[], kind=list)
	history = [r for filename in ("agent-runs.jsonl", "codex-runs.jsonl") for r in shared.reporting.jsonl(os.path.join(shared.M.STATE, filename))]
	for row in procs + ledger + history:
		if not isinstance(row, dict) or not (row.get("agent") or row.get("job")):
			continue
		owner = resolve(row)
		unique(jobs, row.get("agent") or row.get("job"), owner)
		for ident in identities(row):
			unique(ids, ident, owner)

	parts = {key: {"stats": [], "ledger": [], "native": []} for key in (*registry.rows, None)}
	for row in ledger:
		owner = resolve(row)
		parts.get(owner, parts[None])["ledger"].append(dict(row, project_id=owner))
	owners = {}
	for row in stats_rows:
		owner = resolve(row)
		if row.get("file"):
			stem = metrics_runs._transcript_key(row["file"]).rsplit("/", 1)[-1]
			owners[row.get("provider") or metrics_sqlite._registry().DEFAULT_PROVIDER, stem] = owner
		parts.get(owner, parts[None])["stats"].append(dict(row, project_id=owner))
	copies = metrics_sqlite._registry().PC.state_files().read_json(os.path.join(shared.M.STATE, "copies.json"), default={}, kind=dict)
	folders = {}
	for provider, row in usage_events:
		cwd = row[3]
		if cwd not in folders:
			folders[cwd] = registry.of(cwd)
			if not folders[cwd]:
				for job, entry in copies.items():
					if isinstance(entry, dict) and entry.get("path") and metrics_sqlite._registry().cwd_belongs(cwd, entry["path"]):
						folders[cwd] = entry.get("project_id") or jobs.get(job) or (registry.of(entry["source"]) if entry.get("source") else None)
						break
		owner = ids.get(row[2], folders[cwd])
		parts.get(owner, parts[None])["native"].append((provider, row))
	return parts, events, owners


def _project_windows(parts, pricing, project_id=None, request_windows=None, now=None, work_for=None):
	"""Reconcile transcripts and ledger rows under the same identities in All and individual views."""
	keys = [project_id] if project_id else parts
	rows = [row for key in keys for row in parts[key]["stats"]]
	if request_windows is not None:
		rows = metrics_windows._with_request_windows(rows, request_windows, now)
	ledger = [row for key in keys for row in parts[key]["ledger"]]
	for key in keys:
		if parts[key]["native"]:
			rows.extend(_native_runs(parts[key]["native"], pricing, key, now=now))
	return metrics_windows._collect_window_breakdowns(rows, project_id=project_id, ledger_rows=ledger, now=now, work_for=work_for)


def _native_runs(events, pricing, project_id="", now=None):
	"""Represent each provider session once for job matching, keeping exact message totals per window."""
	sessions = {}
	for provider, row in events:
		owner = metrics_usage_rows._usage_project(row) if project_id == "" else project_id
		sessions.setdefault((owner, provider, row[2]), []).append((provider, row))
	now = time.time() if now is None else now
	runs = []
	for (project, provider, sid), items in sessions.items():
		totals = metrics_usage_rows._store_usage_totals(items, pricing, now)
		empty = dict(fresh=0, est_usd=0.0, total_in=0, sessions=0)
		parts = {w: totals[w].get(provider, empty) for w in ("24h", "7d")}
		start = min(row[1] for _, row in items)
		end = max(row[1] for _, row in items)
		runs.append(dict(project_id=project, provider=provider, session=sid, kind="session", model=items[-1][1][4],
		                 start=timefmt.format_utc(start, "%Y-%m-%dT%H:%M"), duration_s=end - start + 59,
		                 fresh=parts["7d"]["fresh"], _native=parts))
	return runs


def _collect_hourly_tokens_24h(stats_rows, now=None, window_days=1, agent_rows=None, bucket_seconds=3600, usage_events=None, project_id=None, owners=None, request_windows=None, rolling_series=None, roles=None, unknown=None):
	"""Return token buckets of BUCKET_SECONDS (default one hour; 900 = 15 min) for a trailing window, cached per range for dashboard refreshes.

	The prefixed keys hold the partitions by work. UNKNOWN receives the last request for each unidentified run."""
	now_ts = time.time() if now is None else float(now)
	window_days = max(1, int(window_days))
	bucket_seconds = max(60, int(bucket_seconds))
	hour_count = window_days * 86400 // bucket_seconds
	cache_key = window_days if bucket_seconds == 3600 else (window_days, bucket_seconds)
	if project_id:
		cache_key = (cache_key, project_id)
	end_hour = int(now_ts // bucket_seconds) * bucket_seconds
	cutoff = now_ts - window_days * 86400 if bucket_seconds == 900 or window_days == 7 else end_hour - (hour_count - 1) * bucket_seconds
	start_hour = int(cutoff // bucket_seconds) * bucket_seconds
	if usage_events is None:
		usage_events = metrics_usage_rows._store_usage_events(start_hour)
	pricing = getattr(shared.bound("M"), "CONFIG", {}).get("pricing")
	if roles is None:
		roles = _roles(stats_rows)
	inputs_key = (tuple(hash(repr(row)) for row in stats_rows or ()), hash(usage_events), hash(tuple((owners or {}).items())),
	              request_windows is not None, rolling_series is not None, repr(pricing),
	              hash(frozenset(roles["masters"])), hash(frozenset(roles["agents"])),
	              hash(frozenset(roles.get("work", {}).items())), roles.get("kind_settings", ""))
	cache = metrics_usage_rows._HOURLY_CACHE.get(cache_key)
	if now is None and cache and cache.get("key") == inputs_key and (now_ts - cache["ts"]) < 15.0:
		if agent_rows is not None:
			agent_rows.extend(cache.get("agents", []))
		if request_windows is not None:
			request_windows.update(cache["window_rows"])
		if rolling_series is not None:
			rolling_series.update(cache["rolling_series"])
		if unknown is not None:
			unknown.update(cache["unknown"])
		return cache["data"]

	reg = metrics_sqlite._registry()
	cuts = (("24h", now_ts - 86400), ("7d", now_ts - 7 * 86400))
	window_rows = {}
	charts = {"main": (cutoff, bucket_seconds, {})}
	if rolling_series is not None:
		charts.update({"24h": (cuts[0][1], 900, {}), "7d": (cuts[1][1], 3600, {})})
	labels = {provider.NAME for provider in reg.iter_providers() if provider.CHART_LABEL}
	unsure = {}

	def _add(prov, ts_epoch, inp, cc, out, cr, reqs=1, model=None, measured=None, hour=0, extra=None, who=("other", "")):
		"""Count one request in its provider and work partition."""
		if ts_epoch is None or not cutoff <= ts_epoch <= now_ts:
			return
		p = str(prov or reg.DEFAULT_PROVIDER).lower()
		inp, cc, out, cr, reqs = int(inp or 0), int(cc or 0), int(out or 0), int(cr or 0), int(reqs or 0)
		if measured is not None and ts_epoch >= cuts[-1][1]:
			cost = reg.estimate_usd(dict(model=model, input=inp, cache_read=cr, cache_creation=cc, output=out, cache_creation_1h=hour, price_extra=extra,
			                             time=ts_epoch), pricing)
			for key, lo in cuts:
				if ts_epoch >= lo:
					part = measured[key]
					part["fresh"] += inp + cc + out
					part["total_in"] += inp + cc + cr
					part["est_usd"] += cost
					shared.P.mark_unpriced(part, reg.unpriced(dict(model=model, provider=p, input=inp, cache_creation=cc, output=out, cache_read=cr), pricing))
					part["sessions"] = 1
		fresh = inp + cc + out
		for lo, step, chart in charts.values():
			if ts_epoch < lo:
				continue
			h = int(ts_epoch // step) * step
			by_hour = chart.setdefault((p, who[0]), {})
			b = by_hour.get(h)
			if b is None:
				by_hour[h] = [inp, cc, out, cr, fresh, reqs]
			else:
				b[0] += inp
				b[1] += cc
				b[2] += out
				b[3] += cr
				b[4] += fresh
				b[5] += reqs
		if who[0] == "unknown":
			run = (p, who[1])
			unsure[run] = max(ts_epoch, unsure.get(run, ts_epoch))

	recorded_work = {}
	for row in stats_rows or ():
		path = row.get("file")
		if path and (row.get("job_kind") or row.get("agent_kind") or row.get("run_id") or row.get("kind") in ("review", "audit")):
			work = _work(roles, row=row)
			if work != "unknown":
				provider = str(row.get("provider") or shared.P.DEFAULT_PROVIDER).lower()
				file_key = provider, metrics_runs._transcript_key(path)
				if recorded_work.setdefault(file_key, work) != work:
					recorded_work[file_key] = "unknown"

	def _who(sid, child=False, path="", provider=""):
		key = session_roles.session_key(sid)
		work = _work(roles, sid=key, child=child)
		if recorded_work and path and work in ("other", "unknown") and ("session", key) not in roles.get("work", {}):
			# Statistics may name this transcript relative to the provider's transcript folder.
			name = metrics_runs._transcript_key(path)
			while name:
				if hint := recorded_work.get((provider.lower(), name)):
					return hint, key
				name = name.partition("/")[2]
		return work, key

	for prov, (_mid, stamp, _sid, _cwd, _model, inp, cc, out, cr, _usd) in usage_events:
		if start_hour <= stamp <= now_ts:
			_add(prov, stamp, inp, cc, out, cr, who=_who(_sid))

	metrics_usage_rows._load_usage_rows()
	parsed_paths = set()
	contexts, launches, bindings = {}, {}, {}
	try:
		if getattr(shared.M, "PROJECTS", None):
			# Sub-agents can write their transcripts under a different project's master.
			sessions = [dict(s, project_id=k) for k in shared.M.PROJECTS.rows for s in shared.P.discover_sessions(shared.M.PROJECTS.folder(k))]
		else:
			sessions = shared.P.discover_sessions(shared.M.PROJECT)
	except Exception:
		sessions = []

	for s in sessions:
		s_prov = s.get("provider") or shared.P.DEFAULT_PROVIDER
		for path, kind in s.get("files") or []:
			if project_id:
				stem = metrics_runs._transcript_key(path).rsplit("/", 1)[-1]
				if (owners or {}).get((s_prov, stem), s.get("project_id")) != project_id:
					continue
			if os.path.abspath(path) in parsed_paths:
				continue
			try:
				st = once.stat(path)
				if st.st_mtime < start_hour - 3600:
					continue
			except OSError:
				continue
			fmt = metrics_usage_rows._transcript_format(path, st)
			# only the session's own file can be a master's: every other file belongs to a sub-agent
			child = kind != "session"
			sid = (reg.transcript_agent_id(path) or path) if child else s.get("sid", "")
			who = _who(sid, child, path, s_prov)
			measured = None if request_windows is None else {
				key: dict(fresh=0, total_in=0, est_usd=0.0, sessions=0) for key, _ in cuts}
			try:
				if not shared.P.has_usage_lines(fmt):
					events = metrics_usage_rows._parsed_events(path, fmt, lambda pth, f=fmt: shared.P.parse_transcript(f, pth, include_agents=True), st)
					metrics_usage_rows._agent_context(events, contexts, launches, bindings, s.get("sid", ""), s_prov)
					for ev in events:
						if ev.get("kind") == "request":
							_add(s_prov, metrics_usage_rows._iso_to_utc_epoch(ev.get("ts")),
							     ev.get("input"), ev.get("cache_creation"),
							     ev.get("output"), ev.get("cache_read"), model=ev.get("model"), measured=measured, extra=ev.get("price_extra"), who=who)
				else:
					for ts_epoch, inp, cc, out, cr, model, hour, extra in metrics_usage_rows._claude_usage_rows(path, fmt, st):
						_add(s_prov, ts_epoch, inp, cc, out, cr, model=model, measured=measured, hour=hour, extra=extra, who=who)
			except Exception:
				continue
			parsed_paths.add(os.path.abspath(path))
			if measured is not None:
				window_rows[os.path.abspath(path)] = dict(provider=s_prov, kind=kind, file=os.path.abspath(path),
				                                          session=s.get("sid"), project_id=s.get("project_id", "home"),
				                                          start=timefmt.format_utc(st.st_mtime, "%Y-%m-%dT%H:%M"),
				                                          _request_windows=measured)

	if not project_id:
		metrics_usage_rows._evict_usage_rows({p for s in sessions for p, _k in (s.get("files") or [])})
	metrics_usage_rows._save_usage_rows()

	# Fallback for stats_rows whose transcript file was not parsed on disk (e.g. synthetic fixtures or moved logs)
	# Thousands of rows with relative paths: the working folder is asked once, not twice per row as os.path.abspath does.
	cwd = None if metrics_sqlite._registry().PC.is_windows() else os.getcwd()
	def full(p):
		"""os.path.abspath(p) with the working folder asked above."""
		return os.path.abspath(p) if cwd is None else os.path.normpath(os.path.join(cwd, p))
	for r in stats_rows or []:
		fp = r.get("file") or ""
		r_prov = r.get("provider") or shared.P.DEFAULT_PROVIDER
		labels.add(r_prov)
		if fp and full(fp) in parsed_paths:
			continue
		if fp and full(os.path.join(shared.M.PROJECT, fp)) in parsed_paths:
			continue
		# 10.8.1: session-stats stores Claude rows relative to ~/.claude/projects/<mangled>/ ("<sid>.jsonl",
		# "<sid>/subagents/agent-x.jsonl"): such a row is the same transcript as a parsed path ending in it (no second count)
		if fp and not os.path.isabs(fp):
			tail = os.sep + os.path.normpath(fp)
			if any(p.endswith(tail) for p in parsed_paths):
				continue
		st_ep = metrics_usage_rows._iso_to_utc_epoch(r.get("start"))
		if st_ep is None and r.get("start"):
			try:
				st_ep = float(shared.reporting.utc_epoch(r.get("start")))
			except Exception:
				st_ep = None
		if st_ep is not None and st_ep >= start_hour:
			r_in = r.get("input")
			r_cc = r.get("cache_creation")
			r_out = r.get("output")
			if r_in is None and r_cc is None and r_out is None and r.get("fresh"):
				r_in = r.get("fresh")
			kind = str(r.get("kind") or "")
			child = kind.startswith("agent")
			sid = (r.get("agent_id") or reg.transcript_agent_id(fp)) if child else r.get("session")
			role = _work(roles, sid=session_roles.session_key(sid), row=r, child=child)
			_add(r_prov, st_ep, r_in, r_cc, r_out, r.get("cache_read"), r["requests"] if "requests" in r else 1,
			     who=(role, session_roles.session_key(sid or fp)))

	ordered = _chart_series(*charts["main"], now_ts, labels)
	res = (ordered["all"], ordered)
	# Reuse the existing chart scan. Never copy prompt text into the snapshot or the cache.
	agents = [dict(row, kind="agent:" + launches.get(aid, "")) for aid, row in contexts.items()]
	for (parent, path), launch in bindings.items():
		child = contexts.get(launch["agent_id"], {})
		agents.append(dict(child, kind="agent_path", provider=launch.get("provider") or shared.P.DEFAULT_PROVIDER, agent_id=launch["agent_id"],
		                   agent_path=path, parent=parent, start=launch.get("ts"),
		                   model=launch.get("model") or child.get("model"), effort=launch.get("effort") or child.get("effort")))
	if agent_rows is not None:
		agent_rows.extend(agents)
	if request_windows is not None:
		request_windows.update(window_rows)
	if unknown is not None:
		unknown.update(unsure)
	rolling = {}
	if rolling_series is not None:
		rolling = {key: _chart_series(*charts[key], now_ts, labels) for key in ("24h", "7d")}
		rolling.update(now=now_ts)
		rolling_series.update(rolling)
	if now is None:
		metrics_usage_rows._HOURLY_CACHE[cache_key] = {"ts": now_ts, "key": inputs_key, "data": res, "agents": agents,
		                          "window_rows": window_rows, "rolling_series": rolling, "unknown": unsure}
	return res


WORK = ("master", "tasks", "reviews", "research", "other", "unknown")
COUNTS = ("input", "cache_creation", "output", "cache_read", "fresh", "requests")
_CODING = frozenset(("code", "hard", "fix", "coding"))


def _group(kind, kind_settings):
	"""Map an explicit kind to its work group."""
	kind = str(kind or "").strip().lower()
	if kind in ("review", "audit"):
		return "reviews"
	if kind == "research":
		return "research"
	if kind in ("docs", "sweep", "translate", "test"):
		return "other"
	if kind in _CODING or (kind_settings and shared.ledger.kind_category(kind) == "code"):
		return "tasks"
	return "other" if kind and kind != "?" else ""


def _work(roles, sid="", row=None, child=False):
	"""Find the group by exact run or session ID, then by an explicit kind or a project/job link."""
	row = row or {}
	link = roles.get("work", {})
	for key in (("run", row.get("run_id")), ("session", sid)):
		if group := link.get(key):
			return group
	if not child and row.get("kind", "session") == "session" and sid in roles["masters"] and sid not in roles["agents"]:
		return "master"
	kind = str(row.get("kind") or "")
	if group := _group(row.get("job_kind") or row.get("agent_kind") or (kind if kind in ("review", "audit") else ""), roles.get("kind_settings", "")):
		return group
	job = row.get("job") or row.get("agent") or kind.partition("agent:")[2].partition(":")[0]
	return link.get((row.get("project_id") or "home", job)) or ("other" if child or sid in roles["agents"] else "unknown")


def _ledger_work(roles, row):
	"""Reconcile a ledger-only row without attributing it to a master session."""
	return _work(roles, session_roles.session_key(row.get("agent_id")),
	             dict(row, agent_kind=row.get("agent_kind") or row.get("kind")))


def _roles(stats_rows):
	"""Read the roles and kinds of registered runs once per collection."""
	master = shared.bound("M")
	state = getattr(master, "STATE", None)
	if state is None:
		return {"agents": {}, "masters": set()}
	def collect():
		config = getattr(master, "CONFIG", {})
		settings = [config.get(name) for name in ("kind_categories", "kind_aliases")]
		kind_settings = repr(settings) if any(settings) else ""
		observations = []
		roles = session_roles.usage_index(state, stats_rows or (), observations)
		work = {}
		for row, kind in observations:
			if not (group := _group(kind, kind_settings)):
				continue
			job = row.get("job") or row.get("agent")
			keys = [("run", row.get("run_id")), (row.get("project_id") or "home", job)]
			keys.extend(("session", session_roles.session_key(row.get(k))) for k in ("session", "session_id", "agent_id"))
			for key in keys:
				if key[1] and work.setdefault(key, group) != group:
					work[key] = "unknown"
		return dict(roles, work=work, kind_settings=kind_settings)
	return once.shared(("usage-roles", id(stats_rows)), collect)


def _unknown_runs(unknown, ledger_rows=()):
	"""Last request of each unidentified run by provider, including ledger-only runs."""
	found = {"all": []}
	for (provider, _sid), stamp in unknown.items():
		found["all"].append(stamp)
		found.setdefault(provider, []).append(stamp)
	for row in ledger_rows:
		stamp = metrics_usage_rows._iso_to_utc_epoch(row.get("start"))
		if stamp is not None and row.get("work", "unknown") == "unknown":
			found["all"].append(stamp)
			found.setdefault(row["provider"], []).append(stamp)
	return found


def _chart_series(lo, step, partitions, now, providers):
	"""Roll up disjoint provider/work partitions onto a shared time axis."""
	template = _chart_buckets(lo, now, step)
	totals = {p: {} for p in sorted(providers | {"all"})}
	for (provider, work), hours in partitions.items():
		totals[work + ":" + provider] = hours
		tables = [totals.setdefault(key, {}) for key in (provider, work + ":all", "all")]
		for h, counts in hours.items():
			for table in tables:
				entry = table.get(h)
				if entry is None:
					table[h] = counts.copy()
				else:
					for i, count in enumerate(counts):
						entry[i] += count
	return {key: [dict(row, **dict(zip(COUNTS, hours[h]))) if h in hours else row
	              for h, row in template.items()] for key, hours in totals.items()}


def _chart_buckets(lo, hi, step):
	"""Initialize timestamped buckets, including partial buckets at the edges."""
	return {h: dict(epoch=h, hour=time.strftime("%H:%M", time.localtime(h)),
	                iso=time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(h)),
	                input=0, cache_creation=0, output=0, cache_read=0, fresh=0, requests=0)
	        for h in range(int(lo // step) * step, int(hi // step) * step + 1, step)}


def _chart_with_ledger(rolling, window, rows):
	"""Plot ledger-only token estimates once, without changing the cached request series."""
	series = rolling.get(window, {})
	if not rows or not series:
		return series
	now = rolling["now"]
	step, period = (900, 86400) if window == "24h" else (3600, 7 * 86400)
	result = dict(series)
	empty = list(_chart_buckets(now - period, now, step).values())
	changed = set()
	origin = result["all"][0]["epoch"]
	for row in rows:
		stamp = metrics_usage_rows._iso_to_utc_epoch(row.get("start"))
		if stamp is None or not now - period <= stamp <= now:
			continue
		provider, work = row["provider"], row.get("work", "unknown")
		index = (int(stamp // step) * step - origin) // step
		for key in ("all", provider, work + ":all", work + ":" + provider):
			if key not in changed:
				result[key] = result.get(key, empty).copy()
				changed.add(key)
			bucket = result[key][index].copy()
			bucket["input"] += row["input"]
			bucket["fresh"] += row["input"]
			result[key][index] = bucket
	return result
