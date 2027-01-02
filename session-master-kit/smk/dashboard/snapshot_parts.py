"""Parts of the snapshot: self-test, notes, statistics refresh, agent statistics, context and usage totals."""
import copy
import os
import re
import threading
import time

from smk.base.binding import for_master
from smk.base import timefmt
from smk.dashboard import metrics_usage_rows
from smk.dashboard import render
from smk.dashboard import shared
from smk.dashboard import snapshot_cache
from smk.project import folders


_FAST_COPIES_STATE = {"busy": False, "answer": None, "async": False}


def _fast_copies():
	"""Return {"state": "on" | "off" | "unknown", "reason": text}: can agent copies be copy-on-write clones (copies.fast_copies).

	The server probes in a background thread, so a request never waits for the file system; until the first answer the state
	is "unknown". The probe module caches the answer per pair of volumes for hours. `--json` probes in line.
	"""
	st = _FAST_COPIES_STATE
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, shared.submod)

	def probe():
		"""Run the probe and keep its answer; a failure leaves the answer unknown."""
		try:
			st["answer"] = copies.fast_copies()
		except Exception:	# a check that cannot run must not break the panel
			st["answer"] = {"state": "unknown", "reason": "the check could not run."}
		finally:
			st["busy"] = False
	if not st["async"]:
		probe()
	elif not st["busy"]:
		st["busy"] = True
		threading.Thread(target=probe, daemon=True).start()
	return st["answer"] or {"state": "unknown", "reason": "checking."}


def _provider_self_test(general_settings, stats_rows, force=False):
	"""Run the provider self-test (at most every 10 minutes unless FORCE); never raises. See provider_self_test.py."""
	if shared.PST is None or os.environ.get("MASTER_NO_SELF_TEST") == "1":
		return {"providers": [], "changed": False}
	try:
		notes_path = folders.improvement_ledger(shared.M.PROJECT_RECORD)
		return shared.PST.run_throttled(general_settings.get("providers_catalog") or [], stats_rows, notes_path, shared.M.STATE, force=force)
	except Exception as ex:
		return {"providers": [], "changed": False, "error": str(ex)}


def _collect_improvement_notes_detail(path=None):
	"""Collect active self-improvement notes from the append-only project ledger."""
	try:
		notes_path = path or folders.improvement_ledger(shared.M.PROJECT_RECORD)
		items = {}
		for row in shared.PC.state_files().read_rows(notes_path):	# a torn line is skipped, the other notes stay visible
			ident = row.get("note_id")
			if not ident:
				continue
			if row.get("event") == "add":
				items[ident] = dict(row)
			elif ident in items and row.get("event") == "comment":
				items[ident].setdefault("comments", []).append({"ts": row["ts"], "text": row["text"]})
			elif ident in items:
				items[ident].update(row)
		active = [row for row in items.values() if row.get("status", "open") in ("open", "doing", "blocked")]
		status_order = {"doing": 0, "open": 1, "blocked": 2}
		return sorted(active, key=lambda row: (status_order.get(row.get("status", "open"), 1), row.get("created_at", ""), row.get("note_id", "")))
	except Exception:
		return []


_LAST_STATS_REFRESH = [0.0]
_STATS_REFRESH_INTERVAL = 15.0


def _maybe_refresh_stats():
	"""Record the session statistics at most every refresh interval (off with MASTER_NO_STATS=1); errors are ignored."""
	if os.environ.get("MASTER_NO_STATS") == "1":
		return
	now = time.time()
	if now - _LAST_STATS_REFRESH[0] < _STATS_REFRESH_INTERVAL:
		return
	_LAST_STATS_REFRESH[0] = now
	try:
		shared.M.run_stats(["record"], quiet=True)
	except Exception:
		pass


def _unread_by_agent(active_agents, inbox_posts, inbox_cur):
	"""Same shared cursor and exact recipient as master.py inbox --for NAME."""
	counts = {}
	for post in inbox_posts[inbox_cur:]:
		to = post.get("to")
		if to in active_agents and not post.get("handled"):
			counts[to] = counts.get(to, 0) + 1
	return counts


def _active_agent_stats(agents, rows, lock=None):
	"""Attach at most one recording to each live registration. Historical rows still feed the charts."""
	lock = lock or {}
	if not agents:
		return {}
	by_id = {e["agent_id"]: name for name, e in agents.items() if e.get("agent_id")}
	latest = {}
	bound = {}
	owner = lock.get("thread_id") or lock.get("session_id")

	def offer(name, row, exact=False, strict=False):
		"""Keep ROW for NAME if it is the newest one of the present registration; EXACT = its session is the registered one,
		STRICT = it must have started after the registration, without the grace of a minute."""
		# Registry timestamps are local. Transcript start is UTC with minute precision.
		added = agents[name].get("added")
		start = metrics_usage_rows._iso_to_utc_epoch(row.get("started") or row.get("start")) or 0	# older rows: minutes only
		registered = timefmt.parse_local(added, "%Y-%m-%d %H:%M:%S")
		if not exact and registered is not None and (start + (0 if strict else 60) < registered if start else strict):
			return
		if name not in latest or start >= latest[name][0]:
			latest[name] = (start, row)

	loose = []	# recordings of kind plain "agent" that no registration claims by id or label
	for row in rows:
		kind = row.get("kind") or ""
		if kind in ("agent_path", "codex_path") and lock and row.get("parent") and row["parent"] == (lock.get("thread_id") or lock.get("session_id")):
			bound[row["agent_path"]] = row
			continue
		if kind == "session":	# an agent run as its own program (`claude -p`)
			sid = str(row.get("session") or "")
			name = by_id.get(sid) or row.get("job")	# recorded before the session id was registered: no job
			reg = agents.get(name)
			if reg is None or row.get("archived") or row.get("idle") or shared.P.is_session_key(sid, owner) or sid == lock.get("session_id"):
				continue
			if reg.get("agent_id"):
				if reg["agent_id"] == sid:	# a resumed session started before its latest registration
					offer(name, row, exact=True)
			elif row.get("job") and row.get("project_id", "home") == shared.M.entry_key(reg):
				offer(name, row, strict=True)
			continue
		if (kind != "agent" and not kind.startswith("agent:")) or row.get("archived") or row.get("idle"):
			continue
		path = row.get("file") or ""
		stem = os.path.splitext(os.path.basename(path))[0]
		aid = row.get("agent_id") or shared.P.transcript_agent_id(path)
		name = by_id.get(aid) or kind.partition(":")[2].partition(":")[0] or stem
		if name not in agents:	# "agent:T149 dashboard fix wave A:sonnet" -> the registered job "t149-dash-fix-a-..."
			words = set(re.findall(r"[a-z0-9]+", name.lower()))
			first = name.lower().split(" ")[0]
			cands = [n for n in agents if n.lower().startswith(first) and not n.lower()[len(first):len(first) + 1].isdigit()]
			if cands and first[:1] == "t" and first[1:].isdigit():
				name = max(cands, key=lambda n: len(words & set(re.findall(r"[a-z0-9]+", n.lower()))))
		if name not in agents and kind == "agent" and aid not in by_id:
			loose.append((metrics_usage_rows._iso_to_utc_epoch(row.get("start")) or 0, row))
		if name not in agents or (aid and agents[name].get("agent_id") not in (None, aid)):
			continue
		offer(name, row)
	result = {name: pair[1] for name, pair in latest.items()}
	unbound = [n for n, e in agents.items() if n not in result and not e.get("agent_id")]
	if len(unbound) == 1 and loose:	# the one registration without a recording takes the newest unlabelled one started after it
		added = agents[unbound[0]].get("added")
		t0 = timefmt.parse_local(added, "%Y-%m-%d %H:%M:%S") or 0
		fresh = [p for p in loose if p[0] + 60 >= t0]
		if fresh:
			result[unbound[0]] = max(fresh, key=lambda p: p[0])[1]
	for name, reg in agents.items():
		# A resumed agent can take more than one brief. Its launch can predate the current job.
		marker = re.search(r"(?:^|\s)agent_path=(/root/[\w./-]+)(?:\s|$)", reg.get("what") or "")
		if marker and marker[1] in bound and reg.get("owner") == lock.get("name"):
			row = bound[marker[1]]
			if not reg.get("agent_id") or reg["agent_id"] == row["agent_id"]:
				result[name] = row
	return result


def _live_codex_stats(reg):
	"""Read the live foreground rollout, including launches from registered working copies."""
	provider = shared.P.get_provider("gpt")
	sid = reg.get("agent_id")
	if not sid and reg.get("work_dir"):
		log = os.path.join(reg["work_dir"], "codex.log")
		try:
			if os.path.getmtime(log) + 1 >= (shared.ledger.epoch(reg.get("added")) or 0):
				with open(log, encoding="utf-8", errors="replace") as stream:
					sid = provider.agent_startup(stream.read(8192).splitlines()).get("agent_id")
		except OSError:
			pass
	if not sid:
		return {}
	root = shared.M.PROJECTS.folder(shared.M.entry_key(reg)) if shared.M.PROJECTS else shared.M.PROJECT
	run = reg.get("agent_run") or {}
	from smk.copies import copies
	copy = for_master(copies, shared.submod).copy_path(reg["agent"]) if os.path.isfile(os.path.join(shared.M.STATE, "copies.json")) else None
	path = provider._session_transcript(sid, tuple(p for p in (root, run.get("root"), copy) if p))
	if not path:
		return {}
	events = metrics_usage_rows._parsed_events(path, "codex", lambda p: shared.P.parse_transcript("codex", p, include_agents=True))
	contexts = {}
	metrics_usage_rows._agent_context(events, contexts, {}, {}, sid, "gpt")
	return dict(contexts[sid], file=path) if sid in contexts else {}


def _context_part(live, stats_rows, context_rows, quick=False):
	"""(context gauges of the master and its running sub-agents, context limits of the master, {agent name: source files}) for the
	LIVE part of a snapshot; CONTEXT_ROWS = further agent recordings found in transcripts; QUICK = measure no work folder."""
	lock, active_agents = live["_lock"], live["_agents"]
	latest_ctx = 0
	latest_model = ""
	latest_prov = ""
	latest_row = {}
	latest_timing = render._recorded_session_timing({})
	owner_id = lock.get("thread_id") or lock.get("session_id")
	copilot = lock.get("provider") == "copilot"
	agent_ids = set() if owner_id or copilot else {e.get("agent_id") for e in shared.M.read_procs() if e.get("kind") == "agent"}
	for r in stats_rows:
		if r.get("kind") == "session":
			# Concurrent sessions can update the stats file after the master.
			sid = str(r.get("session") or "")
			if copilot and (not owner_id or r.get("provider") != "copilot"):
				continue
			# with a known owner no other session is the master's; without one, none of a registered agent or job is
			if not shared.P.is_session_key(sid, owner_id) and (owner_id or r.get("job") or sid in agent_ids):
				continue
			latest_row = r
			latest_ctx = int(r.get("last_context") or r.get("peak_context") or 0)
			latest_model = r.get("model") or ""
			latest_prov = r.get("provider") or shared.P.DEFAULT_PROVIDER
			latest_timing = render._recorded_session_timing(r)

	if copilot and owner_id:
		provider = shared.P.get_provider("copilot")
		path = provider._session_path(owner_id)
		ctx = shared.P._last_record(path, "ctx_from_record", 524288, None, True, fmt="copilot") if path else None
		if ctx is not None:
			latest_ctx = ctx
			latest_model = shared.P.last_model(path, fmt="copilot") or latest_model
		elif not latest_row:
			event = max((e for e in provider.usage_events(0) if e[2] == owner_id), key=lambda e: e[1], default=None)
			if event:
				latest_ctx, latest_model = event[5] + event[6] + event[8], event[4] or ""
	limits_settings = shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG)
	limits = shared.P.context_limits(lock.get("provider") or latest_prov or shared.P.DEFAULT_PROVIDER, shared.M.CONFIG, limits_settings,
	                          model=latest_model or None, state=shared.M.STATE)	# the limit for the master's model, as the hook uses it
	log_path = os.path.join(shared.M.STATE, shared.CT.COMPACTIONS_FILE) if shared.CT else None

	sources = {}

	def _compactions(prov_name, session_id, path, key):
		"""Compaction fields for the session shown in a context gauge; the session is remembered under KEY for compaction_history()."""
		prov = shared.P.get_provider(shared.P.canonical_provider(prov_name))
		session_id = session_id if isinstance(session_id, str) else None
		path = path if isinstance(path, str) else None
		summary = prov.compaction_summary(shared.M.PROJECT, session_id, path, log_path) if prov else None
		count, last = summary if summary is not None else (None, None)
		if summary is not None:
			sources[key] = (prov_name, session_id, path, log_path)
			# the transcript may be removed later: keep each entry and its kind in the log (the events are cached, no second read)
			for row in prov.compactions_to_save(log_path, session_id, prov.compaction_events(shared.M.PROJECT, session_id, path, log_path)):
				shared.CT.log_compaction(shared.M.STATE, row)
		return {"compaction_count": count, "last_compaction": last, "compaction_key": key if summary is not None else None}

	# Native observations have no verified output source or context gauge. Never resolve their IDs as CLI logs.
	active_agents = {name: reg for name, reg in active_agents.items() if not reg.get("native")}
	agent_stats = _active_agent_stats(active_agents, stats_rows + context_rows, lock)
	unread_by_agent = _unread_by_agent(active_agents, *live["_inbox"])
	subagent_contexts = []
	agent_sources = {}

	def _work_dir_info(path):
		"""(path, size text) of an agent work folder; the size is cached for a minute (no folder walk per request)."""
		if not path:
			return "", ""
		hit = snapshot_cache._WORK_DIR_SIZES.get(path)
		if quick:
			return path, hit[1] if hit else ""
		if not hit or time.time() >= hit[0]:
			try:
				from smk.agents.workdirs import dir_size_text
				start = time.thread_time()
				text = dir_size_text(path, limit=20000) if os.path.isdir(path) else "missing"
				# A folder that takes long to walk is walked less often: under 0.2 % of a core each.
				hit = (time.time() + min(600.0, max(60.0, 500 * (time.thread_time() - start))), text)
			except OSError:
				hit = (time.time() + 60, "")
			snapshot_cache._WORK_DIR_SIZES[path] = hit
		return path, hit[1]
	for name in active_agents:
		r = agent_stats.get(name, {})
		reg = active_agents[name]
		worker = shared.P.get_provider(reg.get("provider")) if reg.get("provider") else None
		work, sid = (reg.get("agent_run") or {}).get("work"), reg.get("agent_id")
		if not quick and worker and work and sid:
			events = sorted((e for e in worker.managed_usage(work, 0) if e[2] == sid), key=lambda e: e[1])
			if events:
				requests = [dict(kind="session_meta", session_id=sid, ts=timefmt.format_utc(events[0][1]))]
				requests.extend(dict(kind="request", model=e[4], input=e[5], cache_creation=e[6], output=e[7], cache_read=e[8])
				                for e in events)
				rows = {}
				metrics_usage_rows._agent_context(requests, rows, {}, {}, sid, worker.NAME)
				r = {**r, **rows.get(sid, {})}
		if shared.P.canonical_provider(reg.get("provider")) == "gpt" and "agent_path=" not in (reg.get("what") or ""):
			r = {**r, **_live_codex_stats(reg)}
		prov = r.get("provider") or reg.get("provider") or latest_prov or lock.get("provider") or shared.P.DEFAULT_PROVIDER
		requested = re.search(r"registered by master\.py brief, model ([^()]+)\)", reg.get("what") or "")
		model = r.get("model") or reg.get("observed_model") or ""
		cap_model = model or reg.get("requested_model") or reg.get("brief_model")
		own_limit = reg.get("context_limit") or {}
		cap = shared.P.agent_limits(shared.M.CONFIG, prov, cap_model, limits_settings, own_limit.get("tokens"))[0]
		limit_reason = str(own_limit.get("reason") or "") if own_limit.get("tokens") else ""
		last_c = int(r.get("last_context") or r.get("peak_context") or 0)
		peak_c = int(r.get("peak_context") or last_c)
		agent_sources[name] = {"transcript": r.get("file") or "", "status": shared.M.status_abspath(reg) or ""}
		from smk.agents import agent_messages
		subagent_contexts.append({
			"project_id": shared.M.entry_key(reg),
			"name": name, "run_id": for_master(agent_messages, shared.submod).run_id(reg),
			"provider": prov,
			"model": "" if model in ("?", "unknown", prov) or model in shared.P.PROVIDERS else model,
			"effort": r.get("effort") or r.get("reasoning_effort") or reg.get("observed_effort") or reg.get("launch_effort", reg.get("brief_effort")) or "",
			"requested_model": reg.get("requested_model") or (requested.group(1) if requested else ""),
			"inbox_unread": None if live["_inbox"][1] is None else unread_by_agent.get(name, 0),
			"tasks": list(reg.get("tasks") or []),
			"devices": reg.get("devices", []),
			"work_dir": _work_dir_info(reg.get("work_dir"))[0],
			"work_dir_size": _work_dir_info(reg.get("work_dir"))[1],
			"last_tokens": last_c,
			**_compactions(prov, r.get("agent_id") or reg.get("agent_id"), r.get("file"), "agent:" + name),
			"peak_tokens": peak_c,
			"cap": cap,
			"cap_note": "" if limit_reason.startswith("estimate") or not limit_reason else "task override",
			"pct": min(100, int(last_c * 100 / max(cap, 1))),
			"requests": int(r.get("requests") or 0),
			"tokens_total": int(r.get("total_in") or 0) + int(r.get("output") or 0) or None,
			"tokens_fresh": int(r.get("fresh") or 0) or None,
			**render._recorded_session_timing(r),
			"state": reg.get("execution", "RUNNING"),
		})
	native_contexts = [{key: row[key] for key in ("project_id", "name", "state", "provider", "native_id",
	                   "native_path", "tasks", "devices", "run_id") if key in row}
	                   for row in live.get("procs", ()) if row.get("native_id") and row["state"] in ("RUNNING", "WAITING", "FINISHING")]
	master_row = latest_row
	context = {
		"last_tokens": latest_ctx,
		**_compactions(lock.get("provider") or master_row.get("provider") or shared.P.DEFAULT_PROVIDER,
		               owner_id or master_row.get("session"), master_row.get("file"), "master"),
		**latest_timing,
		"hard": int(limits["master_context"]),
		"model": latest_model,
		"provider": "copilot" if copilot else latest_prov,
		"self_compaction": _self_compaction(lock.get("provider") or master_row.get("provider") or shared.P.DEFAULT_PROVIDER),
		"fast_copies": (_FAST_COPIES_STATE["answer"] or {"state": "unknown", "reason": "checking."}) if quick else _fast_copies(),
		"mcp_load": _mcp_load(lock.get("provider") or master_row.get("provider") or shared.P.DEFAULT_PROVIDER,
		                      owner_id or master_row.get("session"), master_row.get("file")),
		"subagents": subagent_contexts[:50] + native_contexts,
	}
	return context, limits, agent_sources, sources


def _self_compaction(prov_name):
	"""The saved switch "self_compaction" and whether the master's provider can do it (else why not)."""
	prov = shared.P.get_provider(shared.P.canonical_provider(prov_name)) or shared.P.get_provider(shared.P.DEFAULT_PROVIDER)
	problem = prov.self_compaction_problem()
	settings = shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG)
	hard = shared.P.role_limit(prov.NAME, "master", shared.M.CONFIG, settings)["tokens"]
	wanted, minutes, tokens = shared.P.safety_net(settings, hard)
	return {"enabled": shared.P.self_compaction_on(settings), "supported": not problem, "reason": problem,
	        "safety_net": {"enabled": wanted, "minutes": minutes, "tokens": tokens, "hard": hard,
	                          "supported": prov.SELF_COMPACT == "mod" and not problem}}


MCP_WARN_TOKENS = 3000	# default of main_context.mcp_warn_tokens


def _mcp_tokens_text(n):
	"""Format an estimated token count as `9.6k` or a plain number."""
	return "%.1fk" % (n / 1000.0) if n >= 1000 else str(int(n))


def _mcp_load(prov_name, session_id, path):
	"""MCP part of the master's context against `main_context.mcp_warn_tokens`, or None when the provider cannot measure it.

	The answer is the provider's estimate plus `limit` and a `warning` / `advice` pair that is set only above the limit (0 turns
	the warning off; a missing or invalid value means MCP_WARN_TOKENS)."""
	prov = shared.P.get_provider(shared.P.canonical_provider(prov_name))
	measured = prov.mcp_context(shared.M.PROJECT, session_id if isinstance(session_id, str) else None,
	                            path if isinstance(path, str) else None) if prov else None
	if not measured:
		return None
	main = shared.M.CONFIG.get("main_context") if isinstance(shared.M.CONFIG.get("main_context"), dict) else {}
	limit = main.get("mcp_warn_tokens", MCP_WARN_TOKENS)
	limit = limit if type(limit) is int and limit >= 0 else MCP_WARN_TOKENS
	answer = dict(measured, limit=limit, warning=None, advice=None)
	if limit and measured["tokens"] > limit:
		largest = ", ".join("%s %s" % (s["name"], _mcp_tokens_text(s["tokens"])) for s in measured["servers"][:3])
		answer["warning"] = "MCP servers add about %s tokens to every request (limit %s). Largest: %s." % (
			_mcp_tokens_text(measured["tokens"]), _mcp_tokens_text(limit), largest)
		answer["advice"] = "Switch off the MCP servers this project does not need; the estimate counts tool names, server instructions and always-loaded tool schemas."
	return answer
