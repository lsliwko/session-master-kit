"""SQLite, activity and token metrics for the local dashboard."""
import calendar
import datetime
import json
import os
import posixpath
import re
import sqlite3
import threading
import time


def bind(master):
	"""Share the dashboard's project and provider adapters, even when launched with -I."""
	global M, P
	M, P = master, master.P


P = None	# the providers registry; bind() sets it, _registry() loads it for unbound use (tests, static exports)


def _registry():
	"""Return the bound providers registry, or load providers/__init__.py from this folder once when the module is used unbound."""
	global P
	if P is None:
		import importlib.util
		import sys
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = importlib.util.spec_from_file_location("smk_providers", os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers", "__init__.py"))
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
		P = mod
	return P


_SQLITE_INSPECT_CACHE = {}
_SQLITE_PROBE_HISTORY = {}
_SQLITE_RECOUNT_S = 120.0


def _sqlite_metrics_path():
	"""Path of the SQLite query-metrics JSONL in the state folder."""
	return os.path.join(M.STATE, "sqlite-metrics.jsonl")


def _percentile(vals, pct):
	"""Nearest-rank percentile of a list of numbers; None for an empty list."""
	if not vals:
		return None
	s = sorted(vals)
	idx = int(round((pct / 100.0) * (len(s) - 1)))
	idx = max(0, min(len(s) - 1, idx))
	return float(s[idx])


def _read_sqlite_metrics(project_id=None):
	"""Read recorded SQLite query metrics from .state/sqlite-metrics.jsonl grouped by DB key."""
	by_db = {}
	rag_reads = {}
	all_ms = []
	total_errors = 0
	metric_rows = 0
	for row in M._jsonl(_sqlite_metrics_path()):
		if not isinstance(row, dict):
			continue
		if project_id and row.get("project_id", "home") != project_id:
			continue
		db_key = _registry().PC.posix_path(str(row.get("db") or "")).lstrip("./")
		if not db_key:
			continue
		try:
			ms = float(row.get("ms"))
		except (TypeError, ValueError):
			continue
		ok = bool(row.get("ok", True))
		ts = row.get("ts")
		try:
			ts_f = float(ts) if ts is not None else 0.0
		except (TypeError, ValueError):
			ts_f = 0.0
		rec = {
			"ts": ts_f,
			"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_f)) if ts_f > 0 else "",
			"tool": str(row.get("tool") or ""),
			"op": str(row.get("op") or "query"),
			"ms": round(ms, 3),
			"ok": ok,
		}
		# Result counts measure search yield, not SQLite's internal pager-cache hit rate.
		try:
			result_count = max(0, int(row["result_count"]))
		except (KeyError, TypeError, ValueError):
			result_count = None
		tool = rec["tool"]
		index = row.get("index")
		if ok and tool in ("doc-search", "code-search") and (result_count is not None or isinstance(index, dict)):
			stats = rag_reads.setdefault(tool + {"mcp": " via MCP", "http": " via REST API"}.get(row.get("via"), ""), {
				"read_count": 0, "matched_reads": 0, "empty_reads": 0, "result_rows": 0, "ms": [],
				"checks": 0, "reused": 0, "changed": 0, "removed": 0, "last_check": "", "last_refresh": "",
			})
			if result_count is not None:
				rec["result_count"] = result_count
				stats["read_count"] += 1
				stats["matched_reads" if result_count else "empty_reads"] += 1
				stats["result_rows"] += result_count
				stats["ms"].append(ms)
			fields = ("reused", "changed", "removed")
			if isinstance(index, dict) and all(type(index.get(k)) is int and index[k] >= 0 for k in fields):
				stats["checks"] += 1
				for k in fields:
					stats[k] += index[k]
				stats["last_check"] = max(stats["last_check"], rec["time"])
				if index["changed"] or index["removed"]:
					stats["last_refresh"] = max(stats["last_refresh"], rec["time"])
		bucket = by_db.setdefault(db_key, {"ms": [], "errors": 0, "recent": []})
		bucket["ms"].append(ms)
		metric_rows += 1
		if not ok:
			bucket["errors"] += 1
			total_errors += 1
		bucket["recent"].append(rec)
		all_ms.append(ms)
	return by_db, all_ms, total_errors, rag_reads, metric_rows


_DISCOVER_CACHE = {}	# (state folder, search index folder) -> (found at, [(name, path)])
_DISCOVER_TTL_S = 30.0	# the folder walk is the cost of a snapshot; a new database shows up within this time (sizes and rows stay live)


def _discover_sqlite_dbs():
	"""Discover SQLite database files under M.STATE (and the external search index folder, SESSION_MASTER_RAG_DIR); the walk is repeated at most every _DISCOVER_TTL_S seconds."""
	key = (M.STATE, _registry().env_rag_dir())
	hit = _DISCOVER_CACHE.get(key)
	if hit and time.time() - hit[0] < _DISCOVER_TTL_S:
		return list(hit[1])
	found = _walk_sqlite_dbs()
	_DISCOVER_CACHE[key] = (time.time(), list(found))
	return found


def _walk_sqlite_dbs():
	"""Walk M.STATE (and the external search index folder) for SQLite database files."""
	found = []
	seen = set()
	roots = [M.STATE]
	rag_env = _registry().env_rag_dir()
	if rag_env and os.path.isdir(rag_env):
		roots.append(os.path.abspath(rag_env))
	for root in roots:
		if not root or not os.path.isdir(root):
			continue
		for dirpath, dirnames, filenames in os.walk(root):
			dirnames[:] = sorted(d for d in dirnames if not d.startswith(".git") and not (dirpath == root and d == "agents"))	# agent working copies are not live databases
			for fn in sorted(filenames):
				low = fn.lower()
				if low.endswith(("-wal", "-shm", "-journal")):
					continue
				if not low.endswith((".sqlite", ".sqlite3", ".db")):
					continue
				full = os.path.abspath(os.path.join(dirpath, fn))
				if full in seen:
					continue
				seen.add(full)
				try:
					rel = _registry().PC.posix_path(os.path.relpath(full, M.STATE))
					if rel.startswith(".."):
						rel = os.path.basename(full)
				except Exception:
					rel = fn
				if getattr(M, "PROJECTS", None) and root != M.STATE:
					rel = "rag/" + _registry().PC.posix_path(os.path.relpath(full, root))
				found.append((rel, full))
	return found


def _inspect_sqlite_db(rel, full):
	"""Inspect one SQLite DB read-only (cached by file+WAL mtime/size) plus a lightweight live read probe."""
	try:
		st = os.stat(full)
	except OSError as exc:
		return {"name": rel, "path": full, "status": "error", "error": str(exc)}
	wal_path = full + "-wal"
	shm_path = full + "-shm"
	try:
		wal_st = os.stat(wal_path)
		wal_bytes, wal_mtime_ns = wal_st.st_size, wal_st.st_mtime_ns
	except OSError:
		wal_bytes, wal_mtime_ns = 0, 0
	try:
		shm_bytes = os.stat(shm_path).st_size
	except OSError:
		shm_bytes = 0

	cache_key = (full, st.st_mtime_ns, st.st_size, wal_mtime_ns, wal_bytes)
	cached = _SQLITE_INSPECT_CACHE.get(full)
	probe_ms = None
	conn = None
	try:
		conn = sqlite3.connect(P.sqlite_ro_uri(full), uri=True, timeout=1.0)	# 10.8.1: percent-encoded file URI
		conn.execute("PRAGMA query_only = ON")
		tp0 = time.perf_counter()
		conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
		probe_ms = round((time.perf_counter() - tp0) * 1000.0, 3)

		# Row counts are recomputed when the files changed, but at most every _SQLITE_RECOUNT_S seconds while a WAL keeps changing.
		if cached and (cached.get("cache_key") == cache_key or time.time() - cached.get("at", 0.0) < _SQLITE_RECOUNT_S):
			info = dict(cached["info"])
		else:
			objs = conn.execute(
				"SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','index')"
			).fetchall()
			jm_row = conn.execute("PRAGMA journal_mode").fetchone()
			ps_row = conn.execute("PRAGMA page_size").fetchone()
			pc_row = conn.execute("PRAGMA page_count").fetchone()
			fc_row = conn.execute("PRAGMA freelist_count").fetchone()
			uv_row = conn.execute("PRAGMA user_version").fetchone()
			av_row = conn.execute("PRAGMA auto_vacuum").fetchone()

			journal_mode = str(jm_row[0]).lower() if jm_row and jm_row[0] else "unknown"
			page_size = int(ps_row[0]) if ps_row and ps_row[0] is not None else 0
			page_count = int(pc_row[0]) if pc_row and pc_row[0] is not None else 0
			freelist_count = int(fc_row[0]) if fc_row and fc_row[0] is not None else 0
			user_version = int(uv_row[0]) if uv_row and uv_row[0] is not None else 0
			auto_vacuum = int(av_row[0]) if av_row and av_row[0] is not None else 0

			fts_bases = [n for n, t, s in objs if t == "table" and s and "VIRTUAL TABLE" in s.upper()]
			shadow = set()
			for b in fts_bases:
				for suf in ("_data", "_idx", "_content", "_docsize", "_config"):
					shadow.add(b + suf)

			tables = []
			total_rows = 0
			for n, t, _s in objs:
				if t != "table" or n.startswith("sqlite_") or n in shadow or n in fts_bases:
					continue
				esc_n = n.replace('"', '""')
				try:
					cnt = int(conn.execute(f'SELECT count(*) FROM "{esc_n}"').fetchone()[0])
				except Exception:
					cnt = 0
				tables.append({"name": n, "rows": cnt})
				total_rows += cnt
			tables.sort(key=lambda r: (-r["rows"], r["name"]))
			indexes = sorted(
				n for n, t, _s in objs
				if t == "index" and not n.startswith("sqlite_autoindex_")
			)
			info = {
				"journal_mode": journal_mode,
				"page_size": page_size,
				"page_count": page_count,
				"freelist_count": freelist_count,
				"user_version": user_version,
				"auto_vacuum": auto_vacuum,
				"fts_tables": sorted(fts_bases),
				"tables": tables,
				"table_count": len(tables),
				"index_count": len(indexes),
				"indexes": indexes[:40],
				"total_rows": total_rows,
				"error": "",
			}
			_SQLITE_INSPECT_CACHE[full] = {"cache_key": cache_key, "info": info, "at": time.time()}
	except Exception as exc:
		info = {
			"journal_mode": "unknown",
			"page_size": 0,
			"page_count": 0,
			"freelist_count": 0,
			"user_version": 0,
			"auto_vacuum": 0,
			"fts_tables": [],
			"tables": [],
			"table_count": 0,
			"index_count": 0,
			"indexes": [],
			"total_rows": 0,
			"error": str(exc),
		}
	finally:
		if conn is not None:
			try:
				conn.close()
			except Exception:
				pass

	if probe_ms is not None:
		hist = _SQLITE_PROBE_HISTORY.setdefault(rel, [])
		hist.append(probe_ms)
		if len(hist) > 60:
			del hist[:-60]
		probe_avg = round(sum(hist) / len(hist), 3)
		probe_p95 = round(_percentile(hist, 95) or probe_ms, 3)
	else:
		probe_avg = None
		probe_p95 = None

	wasted_bytes = int(info["freelist_count"]) * int(info["page_size"])
	wasted_pct = round(info["freelist_count"] * 100.0 / info["page_count"], 1) if info["page_count"] else 0.0
	size_bytes = int(st.st_size)
	total_bytes = size_bytes + int(wal_bytes) + int(shm_bytes)
	mtime_epoch = max(st.st_mtime, (wal_mtime_ns / 1e9) if wal_mtime_ns else 0.0)
	return {
		"name": rel,
		"path": full,
		"size_bytes": size_bytes,
		"wal_bytes": int(wal_bytes),
		"shm_bytes": int(shm_bytes),
		"total_bytes": total_bytes,
		"mtime_epoch": round(mtime_epoch, 3),
		"mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mtime_epoch)) if mtime_epoch > 0 else "",
		"wasted_bytes": wasted_bytes,
		"wasted_pct": wasted_pct,
		"probe_ms": probe_ms,
		"probe_avg_ms": probe_avg,
		"probe_p95_ms": probe_p95,
		"probe_samples": len(_SQLITE_PROBE_HISTORY.get(rel) or []),
		**info,
	}


def _guard_savings():
	"""Count each advisory once. Context overruns may overlap rereads, so never sum them as savings."""
	seen = set()
	totals = dict(reread=0, tip=0, context=0, priced=0, estimated=0, potential_tokens=0,
	              potential_usd=0.0, tokens_saved=0, usd_saved=0.0)
	ledger = os.path.join(M.STATE, "guard-savings.jsonl")
	totals["ledger_present"] = os.path.isfile(ledger)
	for row in M._jsonl(ledger):
		guard, key = row.get("guard"), row.get("event_id")
		if guard not in ("reread", "tip", "context") or (key and key in seen):
			continue
		if key:
			seen.add(key)
		totals[guard] += 1
		for field in ("tokens_saved", "usd_saved", "potential_tokens", "potential_usd"):
			totals[field] += row.get(field) or 0
		totals["estimated"] += bool(row.get("potential_tokens"))
		totals["priced"] += row.get("potential_usd") is not None
	if not totals["priced"] or totals["priced"] != totals["estimated"]:
		totals["potential_usd"] = None
	return totals


def _collect_sqlite_stats(project_id=None):
	"""Collect size, storage/PRAGMA, row counts, and query timing metrics for all SQLite DBs."""
	metrics_by_db, all_ms, total_errors, rag_read_metrics, metric_rows = _read_sqlite_metrics(project_id) if project_id else _read_sqlite_metrics()
	rag_reads = {}
	for tool, row in rag_read_metrics.items():
		count = row["read_count"]
		files = row["reused"] + row["changed"]
		rag_reads[tool] = {
			**{k: v for k, v in row.items() if k != "ms"},
			"reuse_pct": round(row["reused"] * 100.0 / files, 1) if files else None,
			"yield_pct": round(row["matched_reads"] * 100.0 / count, 1) if count else 0.0,
			"avg_command_ms": round(sum(row["ms"]) / count, 2) if count else None,
			"p95_command_ms": _percentile(row["ms"], 95),
		}
	dbs = []
	shown_ms = []	# query timings of the listed databases only, so the totals match the rows
	for rel, full in _discover_sqlite_dbs():
		if getattr(M, "PROJECTS", None):
			owner = next((k for k in M.PROJECTS.rows if os.path.dirname(full) == M.PROJECTS.index(k)), "home")
			if project_id and owner != project_id:
				continue
		d = _inspect_sqlite_db(rel, full)
		if "size_bytes" not in d:	# the file vanished between discovery and inspection
			continue
		m = metrics_by_db.get(rel) or metrics_by_db.get(os.path.basename(full))
		if m and m["ms"]:
			ms_list = m["ms"]
			shown_ms.extend(ms_list)
			last_rec = m["recent"][-1]
			d["query_count"] = len(ms_list)
			d["error_count"] = int(m["errors"])
			d["avg_query_ms"] = round(sum(ms_list) / len(ms_list), 2)
			d["p95_query_ms"] = round(_percentile(ms_list, 95) or 0.0, 2)
			d["max_query_ms"] = round(max(ms_list), 2)
			d["min_query_ms"] = round(min(ms_list), 2)
			d["last_query_ms"] = round(float(last_rec["ms"]), 2)
			d["last_op"] = last_rec["op"]
			d["last_query_at"] = last_rec["time"]
			d["query_source"] = "recorded"
			d["recent_queries"] = list(reversed(m["recent"][-15:]))
		else:
			d["query_count"] = 0
			d["error_count"] = 0
			d["avg_query_ms"] = None
			d["p95_query_ms"] = None
			d["max_query_ms"] = None
			d["min_query_ms"] = None
			d["last_query_ms"] = None
			d["last_op"] = ""
			d["last_query_at"] = ""
			d["query_source"] = "probe"
			d["recent_queries"] = []
		if d.get("error"):
			d["status"] = "error"
		elif d["wasted_pct"] >= 25.0 or d["error_count"] > 0 or d["wal_bytes"] > max(d["size_bytes"], 4 * 1024 * 1024):
			d["status"] = "warn"
		else:
			d["status"] = "ok"
		if getattr(M, "PROJECTS", None):
			d["project_id"] = owner
		dbs.append(d)

	dbs.sort(key=lambda x: (-x["total_bytes"], x["name"]))
	total_bytes = sum(d["total_bytes"] for d in dbs)
	total_size_bytes = sum(d["size_bytes"] for d in dbs)
	total_wal_bytes = sum(d["wal_bytes"] for d in dbs)
	total_rows = sum(d["total_rows"] for d in dbs)
	total_tables = sum(d["table_count"] for d in dbs)
	total_indexes = sum(d["index_count"] for d in dbs)
	total_wasted = sum(d["wasted_bytes"] for d in dbs)
	total_pages_bytes = sum(d["page_count"] * d["page_size"] for d in dbs)
	wasted_pct = round(total_wasted * 100.0 / total_pages_bytes, 1) if total_pages_bytes else 0.0
	probe_vals = [d["probe_avg_ms"] for d in dbs if d.get("probe_avg_ms") is not None]
	return {
		"sqlite_version": sqlite3.sqlite_version,
		"db_count": len(dbs),
		"total_bytes": total_bytes,
		"total_size_bytes": total_size_bytes,
		"total_wal_bytes": total_wal_bytes,
		"total_rows": total_rows,
		"total_tables": total_tables,
		"total_indexes": total_indexes,
		"total_wasted_bytes": total_wasted,
		"wasted_pct": wasted_pct,
		"total_queries": len(shown_ms),
		"total_errors": total_errors,
		"avg_query_ms": round(sum(shown_ms) / len(shown_ms), 2) if shown_ms else None,
		"p95_query_ms": round(_percentile(shown_ms, 95) or 0.0, 2) if shown_ms else None,
		"max_query_ms": round(max(shown_ms), 2) if shown_ms else None,
		"avg_probe_ms": round(sum(probe_vals) / len(probe_vals), 2) if probe_vals else None,
		"rag_reads": rag_reads,
		"recorded_metric_rows": metric_rows,
		"dbs": dbs,
	}


def _stats_fresh(row):
	"""Return fresh tokens, including rows written before the fresh field was stored."""
	return int(M._num(row.get("fresh"))) or int(sum(M._num(row.get(k)) for k in ("input", "cache_creation", "output")))


def _job_ids(*texts):
	"""Return the task numbers (t<N>) in job names and transcript titles."""
	return set(re.findall(r"\bt(\d+)\b", " ".join(map(str, texts)).lower()))


def _run_span(row):
	"""Return the UTC start and end of a stats row, or two None values."""
	start = M._utc_epoch(row.get("start"))
	return (start, None if start is None else start + M._num(row.get("duration_s")))


def _run_model(row):
	"""Return the provider and model family of a ledger or transcript row."""
	reg = _registry()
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
	return {str(k) for k in (row.get("session"), row.get("session_id"), stem) if k}


def _match_token_runs(stats_rows, ledger_rows):
	"""Map matched ledger rows to transcripts and matched transcripts to their naming ledger rows."""
	reg = _registry()
	synthetic = reg.synthetic_models()
	candidates, by_model = [], {}
	for sr in stats_rows:
		kind = str(sr.get("kind") or "")
		start, end = _run_span(sr)
		if start is None or sr.get("model") in synthetic or not (kind == "session" or kind.startswith("agent")):
			continue
		path = _transcript_key(sr.get("file") or sr.get("transcript_path") or sr.get("transcript"))
		stem = path.rsplit("/", 1)[-1]
		model = _run_model(sr)
		agents = (stem, sr.get("agent_id"), reg.transcript_agent_id(path))
		candidate = (sr, start, end, model, _job_ids(kind), path, agents, _session_keys(sr, stem))
		candidates.append(candidate)
		by_model.setdefault(model, []).append(candidate)

	edges = []
	for lr in ledger_rows:
		finish = M._epoch(lr.get("time"))
		seconds = M._num(lr.get("seconds"))
		begin = None if finish is None else finish - max(0, seconds)
		model = _run_model(lr)
		jobs = _job_ids(lr.get("agent"), *("t%s" % t for t in lr.get("tasks") or []))
		path = _transcript_key(lr.get("transcript_path") or lr.get("transcript") or lr.get("file"))
		sessions = _session_keys(lr)
		agent = str(lr.get("agent_id") or "")
		legacy_task = lr.get("from_stats") and re.fullmatch(r"t\d+", agent)
		pool = candidates if path or sessions or agent else by_model.get(model, ())
		for sr, start, end, sr_model, sr_jobs, sr_path, sr_agents, sr_sessions in pool:
			if sr.get("project_id", "home") != lr.get("project_id", "home"):
				continue
			is_session = sr.get("kind") == "session"
			if path and sr_path and (path == sr_path or sr_path.endswith("/" + path) or path.endswith("/" + sr_path)):
				priority = 0
			elif agent and agent in sr_agents:
				priority = 0
			elif not agent and (not path or is_session) and any(reg.is_session_key(key, sid) for key in sr_sessions for sid in sessions):
				priority = 1
			else:
				if sessions or ((path or agent) and not legacy_task):
					continue
				# The summary stores the start rounded down to a minute.
				if finish is None or finish < start or begin > end + 59:
					continue
				if jobs and sr_jobs and not jobs & sr_jobs:
					continue
				if legacy_task and agent[1:] in sr_jobs:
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
			stats_label[id(sr)] = lr
		elif not (lr.get("agent") and lr.get("agent") == label.get("agent")
				and (score[0] < 2 or (lr.get("run_id") and lr.get("run_id") == label.get("run_id")))):
			continue
		ledger_matched[id(lr)] = sr
	return stats_label, ledger_matched


def _task_events_with_run_tokens(events, ledger_rows, ledger_matched, window=None):
	"""Use transcript totals for linked task events while retaining standalone task entries."""
	runs = {}
	for lr in ledger_rows:
		if id(lr) in ledger_matched and lr.get("agent") and lr.get("tasks"):
			runs.setdefault(lr["agent"], []).append(lr)
	claimed, by_stats = set(), {}
	for i, e in enumerate(events):
		if e.get("kind") != "t" or e.get("event") != "tokens" or e.get("correction") or e.get("tokens") is None:
			continue
		name = str(e.get("agent") or "").partition(" handoff ")[0]
		task = str(e.get("id"))
		ts = M._epoch(e.get("ts"))
		matches = []
		for lr in runs.get(name, ()):
			tasks = list(map(str, lr["tasks"]))
			if task not in tasks or (id(lr), task) in claimed:
				continue
			total = int(M._num(lr.get("tokens")))
			share, remainder = divmod(total, len(tasks))
			if int(M._num(e["tokens"])) == share + (remainder if task == tasks[0] else 0):
				matches.append(lr)
		if matches:
			lr = min(matches, key=lambda r: abs((M._epoch(r.get("time")) or 0) - (ts or 0)))
			claimed.add((id(lr), task))
			by_stats.setdefault(id(ledger_matched[id(lr)]), []).append((i, task, ledger_matched[id(lr)]))
	result = list(events)
	for entries in by_stats.values():
		sr = entries[0][2]
		start, end = _run_span(sr)
		tasks = dict.fromkeys(task for _, task, _ in entries)
		share, remainder = divmod(_stats_fresh(sr), len(tasks))
		amounts = {task: share + (remainder if i == 0 else 0) for i, task in enumerate(tasks)}
		for i, task, _ in entries:
			event = result[i] = dict(events[i], tokens=amounts.pop(task, 0))
			if window is not None:
				lo, hi = window
				if start >= hi or end < lo:
					event["tokens"] = 0
				else:
					event["ts"] = datetime.datetime.fromtimestamp(max(start, lo + 1), datetime.timezone.utc).isoformat(timespec="seconds")
	return result


def _collect_window_breakdowns(stats_rows, project_id=None):
	"""Build daily (24h) and weekly (7d) token usage splits by task group (category) and agent."""
	now = time.time()
	day_lo, week_lo, hi = now - 86400, now - 7 * 86400, now + 60

	ledger_rows = list(M._jsonl(M.LEDGER))
	if project_id:
		ledger_rows = [r for r in ledger_rows if r.get("project_id", "home") == project_id]
	stats_label, ledger_matched = _match_token_runs(stats_rows, ledger_rows)
	evs = M.ledger_events(False) if os.path.exists(M.ledger_path()) else []
	if project_id:
		evs = [r for r in evs if r.get("project_id", "home") == project_id]
	day_events = _task_events_with_run_tokens(evs, ledger_rows, ledger_matched, (day_lo, hi))
	week_events = _task_events_with_run_tokens(evs, ledger_rows, ledger_matched, (week_lo, hi))
	sec_day, _, ov_day = M.report_data(day_lo, hi, overlap=True, events=day_events, stats_rows=stats_rows)
	sec_week, _, ov_week = M.report_data(week_lo, hi, overlap=True, events=week_events, stats_rows=stats_rows)
	for row in ledger_rows:
		ts = M._epoch(row.get("time"))
		if id(row) in ledger_matched or ts is None or ts >= hi:
			continue
		tokens = int(M._num(row.get("tokens")))
		model = row.get("model_id") or row.get("model")
		for lo, totals in ((day_lo, ov_day), (week_lo, ov_week)):
			if ts >= lo:
				totals["fresh"] += tokens
				totals["agents"] += 1
				totals["est_usd"] += _registry().estimate_usd({"model": model, "input": tokens}, M.CONFIG.get("pricing"))

	# Task counts per group (category) from ledger.jsonl so active/done groups always appear
	group_counts = {}
	try:
		facts = M.task_facts(evs)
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
			cat = (facts.get(tid) or {}).get("category") or M.infer_category([], titles.get(tid, "")) or "uncategorized"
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
	by_task_group.sort(key=lambda r: (-r["weekly_tokens"], -r["daily_tokens"], -(r["open"] + r["done"]), r["group"]))
	rest = {k: max(0, tot - sum(r[k] for r in by_task_group)) for k, tot in (
		("daily_tokens", int(ov_day.get("fresh", 0))), ("weekly_tokens", int(ov_week.get("fresh", 0))))}
	rest.update({k: round(max(0.0, tot - sum(r[k] for r in by_task_group)), 2) for k, tot in (
		("daily_usd", float(ov_day.get("est_usd", 0.0))), ("weekly_usd", float(ov_week.get("est_usd", 0.0))))})
	if any(rest.values()):	# usage not tied to a task: the rows add up to the window totals
		by_task_group.append({"group": "unattributed", "open": 0, "done": 0, **rest})

	spans = {}	# id(stats row) -> (start, end) epochs, parsed once

	def _run_overlaps(r, lo, hi):
		"""True when the stats row's run [start, start + duration_s] overlaps the window [lo, hi): its whole totals count in that window."""
		span = spans.get(id(r))
		if span is None:
			span = spans[id(r)] = _run_span(r)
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
		ts = M._epoch(r.get("time"))
		if ts is None or ts < week_lo or ts >= hi:
			continue
		if id(r) in ledger_matched:
			continue
		name = r.get("kind") if r.get("kind") not in (None, "", "?") else (r.get("agent") or "agent")
		model = r.get("model_id") or r.get("model") or ""
		tok = int(M._num(r.get("tokens")))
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
		if lr is not None:
			name = lr.get("agent") or lr.get("kind") or "agent"
			row = _agent_row(name, r.get("model") or lr.get("model_id") or lr.get("model") or "",
			                 r.get("effort") or r.get("reasoning_effort") or lr.get("effort"), lr)
			fresh = _stats_fresh(r)
			row["weekly_tokens"] += fresh
			row["weekly_runs"] += 1
			if r.get("kind") == "session":
				ov_week["sessions"] -= 1
				ov_week["agents"] += 1
			if _run_overlaps(r, day_lo, hi):
				row["daily_tokens"] += fresh
				row["daily_runs"] += 1
				if r.get("kind") == "session":
					ov_day["sessions"] -= 1
					ov_day["agents"] += 1
			continue
		prov = r.get("provider") or _registry().DEFAULT_PROVIDER
		kind = r.get("kind") or "session"
		model = r.get("model") or ""
		if model in _registry().synthetic_models():	# API error / interrupted turn: not a model request
			continue
		kind_short = _registry().MODEL_SUFFIX_RE.sub("", str(kind))
		label = f"{prov} ({kind_short})"
		fresh = _stats_fresh(r)
		row = _agent_row(label, model, r.get("effort") or r.get("reasoning_effort"), r)
		row["weekly_tokens"] += fresh
		row["weekly_runs"] += 1
		if _run_overlaps(r, day_lo, hi):
			row["daily_tokens"] += fresh
			row["daily_runs"] += 1

	over_window = {k: max(0, sum(r[k] for r in agents_map.values()) - int((ov_day if k == "daily_tokens" else ov_week).get("fresh", 0))) for k in ("daily_tokens", "weekly_tokens")}

	# One model, one row: fold the short aliases (opus/sonnet/haiku) into the full model id seen for that family.
	full_ids = {}
	for r in agents_map.values():
		fam = _registry().model_family(r["model"])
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
	by_agent = ranked if getattr(M, "PROJECTS", None) else ranked[:50]
	for row in by_agent:
		efforts = sorted(row.pop("efforts"))
		if efforts:
			row["efforts"] = efforts
	if len(by_agent) < len(ranked):	# the cut rows stay visible so the table adds up to the window totals
		by_agent.append({"agent": f"other ({len(ranked) - 50} more)", "model": "", **{k: sum(r[k] for r in ranked[50:]) for k in ("daily_tokens", "weekly_tokens", "daily_runs", "weekly_runs")}})

	return {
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
		"by_task_group": by_task_group[:50],
		"by_agent": by_agent,
		"by_agent_over_window": {"daily": over_window["daily_tokens"], "weekly": over_window["weekly_tokens"]},
	}


_HOURLY_CACHE = {}
_USAGE_ROWS_CACHE = {}	# transcript path -> {"ino", "offset", "rows": {message id: (epoch, in, cache_creation, out, cache_read)}}
_USAGE_ROWS_LOCK = threading.Lock()
_USAGE_DISK = {"path": None, "saved_at": 0.0, "dirty": False}	# the copy of _USAGE_ROWS_CACHE in the state folder: loaded once per process
_USAGE_DISK_VERSION = 1
_USAGE_SAVE_S = 300.0	# at most one write per this time after the first; a restart reads the bytes appended since from the transcripts


def _usage_rows_path():
	"""Path of the saved transcript usage rows in the state folder; None while the module is unbound."""
	state = getattr(globals().get("M"), "STATE", None)
	return os.path.join(state, "dashboard-usage-rows.json") if state else None


def _load_usage_rows():
	"""Fill the usage row cache from the state folder, once per process and state folder, so a restart parses only new transcript lines.

	A missing, damaged or older-format file is ignored: the transcripts are read again."""
	path = _usage_rows_path()
	with _USAGE_ROWS_LOCK:
		if not path or _USAGE_DISK["path"] == path:
			return
		_USAGE_DISK.update(path=path, saved_at=0.0, dirty=False)
		try:
			with open(path, encoding="utf-8") as f:
				data = json.load(f)
			if data["version"] != _USAGE_DISK_VERSION:
				return
			loaded = {p: {"ino": int(ino), "offset": int(offset), "rows": {mid: tuple(row) for mid, row in rows.items()}}
			          for p, (ino, offset, rows) in data["files"].items()}
			if any(len(row) != 5 for ent in loaded.values() for row in ent["rows"].values()):
				return
		except (OSError, ValueError, KeyError, TypeError, AttributeError):
			return
		for p, ent in loaded.items():
			_USAGE_ROWS_CACHE.setdefault(p, ent)


def _save_usage_rows():
	"""Write the usage row cache (token counts and message ids, no prompt text) to the state folder when it changed, at most every _USAGE_SAVE_S."""
	with _USAGE_ROWS_LOCK:
		path = _USAGE_DISK["path"]
		if not path or not _USAGE_DISK["dirty"] or 0 <= time.time() - _USAGE_DISK["saved_at"] < _USAGE_SAVE_S:
			return
		text = json.dumps({"version": _USAGE_DISK_VERSION, "files": {p: [e["ino"], e["offset"], e["rows"]] for p, e in _USAGE_ROWS_CACHE.items()}},
		                  separators=(",", ":"))
		_USAGE_DISK.update(saved_at=time.time(), dirty=False)
	try:
		_registry().write_atomic(path, text)
	except OSError:
		pass	# a read-only or full state folder costs only the faster start


def _claude_usage_rows(path, fmt=None):
	"""Usage rows of a transcript of the USAGE_LINE_FORMATS format FMT (None = the default format), first row per message id. Reads only
	bytes appended since the last call (complete lines); a shrunk or replaced file is read again from the start.
	Serialized: the dashboard serves requests on several threads."""
	with _USAGE_ROWS_LOCK:
		return _claude_usage_rows_locked(path, fmt)


_PARSED_EVENTS_CACHE = {}


def _parsed_events(path, fmt, parser):
	"""Parsed transcript events of a format without usage lines, cached per path until its mtime or size changes."""
	try:
		st = os.stat(path)
		key = (st.st_mtime_ns, st.st_size, fmt)
	except OSError:
		return parser(path)
	with _USAGE_ROWS_LOCK:
		hit = _PARSED_EVENTS_CACHE.get(path)
	if hit and hit[0] == key:
		return hit[1]
	events = parser(path)
	with _USAGE_ROWS_LOCK:
		_PARSED_EVENTS_CACHE[path] = (key, events)
	return events


def _evict_usage_rows(current_paths):
	"""10.8.1: drop cached transcripts that are no longer discovered (deleted/archived), so a long-running dashboard does not grow."""
	with _USAGE_ROWS_LOCK:
		for p in [p for p in _USAGE_ROWS_CACHE if p not in current_paths]:
			_USAGE_ROWS_CACHE.pop(p, None)
		for p in [p for p in _PARSED_EVENTS_CACHE if p not in current_paths]:
			_PARSED_EVENTS_CACHE.pop(p, None)


def _claude_usage_rows_locked(path, fmt=None):
	"""Parse the lines appended to a transcript since the cached offset and return all cached usage rows; the caller holds the lock.

	Only complete lines are consumed; a truncated or replaced file resets the cache entry.
	"""
	st = os.stat(path)
	ent = _USAGE_ROWS_CACHE.get(path)
	if ent is None or ent["ino"] != st.st_ino or st.st_size < ent["offset"]:
		ent = {"ino": st.st_ino, "offset": 0, "rows": {}}
		_USAGE_ROWS_CACHE[path] = ent
	if st.st_size > ent["offset"]:
		with open(path, "rb") as f:
			f.seek(ent["offset"])
			data = f.read()
		end = data.rfind(b"\n")
		if end >= 0:
			ent["offset"] += end + 1
			_USAGE_DISK["dirty"] = True
			rows = ent["rows"]
			for mid, ts, inp, cc, out, cr in _registry().provider_of_format(fmt).usage_rows(fmt, data[:end + 1].splitlines()):
				if mid not in rows:
					rows[mid] = (_iso_to_utc_epoch(ts), inp, cc, out, cr)
	return list(ent["rows"].values())


def _iso_to_utc_epoch(s):
	"""Parse an ISO-8601 timestamp (naive = UTC, `Z` or `+hh:mm` honoured) to a UTC epoch; None when unparseable."""
	if not s:
		return None
	raw = str(s).strip()
	try:
		dt = datetime.datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw)
		if dt.tzinfo is None:
			return float(calendar.timegm(dt.timetuple()))
		return dt.timestamp()
	except ValueError:
		pass
	for fmt, n in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%dT%H:%M", 16), ("%Y-%m-%d %H:%M", 16)):
		if len(raw) >= n:
			try:
				return float(calendar.timegm(time.strptime(raw[:n], fmt)))
			except ValueError:
				pass
	return None


def _activity_ranges(stats_rows, now=None):
	"""Roll up recorded cost weights by model and time. Legacy rows have only a session start."""
	now = time.time() if now is None else now
	windows = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
	totals = {"": {}}

	def add(stamp, model, weights):
		"""Add one cost-weight map to the all-model and per-model buckets of every range containing `stamp`."""
		if not isinstance(weights, dict):
			return
		model = str(model or "?")
		ranges = ["all"]
		if stamp is not None:
			ranges += [key for key, length in windows.items() if 0 <= now - stamp <= length]
		for name, value in weights.items():
			try:
				weight = int(value)
			except (ValueError, TypeError, OverflowError):
				continue
			for selected in ("", model):
				buckets = totals.setdefault(selected, {})
				for key in ranges:
					counts = buckets.setdefault(key, {})
					counts[name] = counts.get(name, 0) + weight

	for row in stats_rows:
		hours = row.get("activity_hours")
		if hours and isinstance(hours, dict):
			for hour, models in hours.items():
				if isinstance(models, dict):
					stamp = int(hour) if str(hour).isdigit() and len(str(hour)) <= 12 else None
					for model, weights in models.items():
						add(stamp, model, weights)
		else:
			add(_iso_to_utc_epoch(row.get("start")), row.get("model"),
			    {k: v.get("cost_weight", 0) for k, v in (row.get("activities") or {}).items() if isinstance(v, dict)})
	return {model: {key: sorted(counts.items(), key=lambda kv: -kv[1])[:30] for key, counts in buckets.items()}
	        for model, buckets in totals.items()}


def _agent_context(events, contexts, launches, bindings, sid, provider=None):
	"""Bind a brief to the launched child by ID, independent of provider defaults or the parent model. Works on the normalized
	events of any format whose parser emits session_meta / agent_started events (include_agents=True); PROVIDER = the session's."""
	session_id = None
	row = {"kind": "agent", "provider": provider or P.DEFAULT_PROVIDER}
	for ev in events:
		if ev["kind"] == "session_meta" and ev.get("session_id"):
			session_id = ev["session_id"]
			row["start"] = ev.get("ts")
		elif ev["kind"] == "agent_started" and ev.get("agent_id") and ev.get("agent_path"):
			# Child paths repeat between sessions. Only accept starts in the parent's own rollout.
			if session_id and (sid == session_id or sid.endswith("-" + session_id)):
				bindings[session_id, ev["agent_path"]] = dict(ev, provider=row["provider"])
		elif ev["kind"] == "turn_context":
			row.update(model=ev.get("model"), effort=ev.get("effort"))
		elif ev["kind"] == "request":
			row.update(model=ev.get("model"), effort=ev.get("effort"))
			row["last_context"] = int(ev.get("input") or 0) + int(ev.get("cache_read") or 0)
			row["peak_context"] = max(row.get("peak_context", 0), row["last_context"])
			row["requests"] = row.get("requests", 0) + 1
		elif ev["kind"] == "tool_result" and ev.get("agent_id"):
			args = ev.get("args") or {}
			match = re.search(r"(?:briefs|agent-status)/([\w.-]+)\.md\b", str(args.get("message") or args.get("prompt") or ""))
			name = match.group(1) if match else args.get("task_name")
			if name:
				launches[ev["agent_id"]] = name
	if session_id and row.get("model") and (sid == session_id or sid.endswith("-" + session_id)):
		contexts[session_id] = dict(row, agent_id=session_id)


def _store_usage_events(since):
	"""Return native usage events whose session folder belongs to the project or a registered copy."""
	if "M" not in globals():
		return ()
	reg = _registry()
	roots = [r["folder"] for r in M.PROJECTS.rows.values()] if getattr(M, "PROJECTS", None) else [M.PROJECT]
	copies = reg.PC.state_files().read_json(os.path.join(M.STATE, "copies.json"), default={}, kind=dict)
	roots.extend(entry["path"] for entry in copies.values() if isinstance(entry, dict)
	             and isinstance(entry.get("path"), str) and "\0" not in entry["path"] and os.path.isabs(entry["path"]))
	belongs = {}
	events = []
	for provider in reg.iter_providers():
		seen = set()
		for row in provider.usage_events(since):
			mid, _stamp, sid, cwd = row[:4]
			if not isinstance(cwd, str) or "\0" in cwd or not os.path.isabs(cwd):
				continue
			if cwd not in belongs:
				belongs[cwd] = any(reg.cwd_belongs(cwd, root) for root in roots)
			if belongs[cwd] and (sid, mid) not in seen:
				seen.add((sid, mid))
				events.append((provider.NAME, row))
	return tuple(events)


def _store_usage_totals(events, pricing, now=None):
	"""Summarize native usage per provider for the provider table and its rolling usage windows."""
	now = time.time() if now is None else now
	windows = (("all", float("inf")), ("24h", 86400), ("7d", 7 * 86400))
	totals = {key: {} for key, _ in windows}
	for provider, (_mid, stamp, sid, _cwd, model, inp, cc, out, cr, usd) in events:
		if usd is None:
			usd = _registry().estimate_usd(dict(model=model, input=inp, cache_creation=cc, output=out, cache_read=cr), pricing)
		for key, length in windows:
			if not 0 <= now - stamp <= length:
				continue
			row = totals[key].setdefault(provider, dict(fresh=0, total_in=0, cache_read=0, est_usd=0.0, sessions=set()))
			row["fresh"] += inp + cc + out
			row["total_in"] += inp + cc + cr
			row["cache_read"] += cr
			row["est_usd"] += usd
			row["sessions"].add(sid)
	for by_provider in totals.values():
		for row in by_provider.values():
			row["sessions"] = len(row["sessions"])
	return totals


def _add_unattributed(groups, window, usage):
	"""Add native provider USAGE rows to the unattributed entry of GROUPS, so the groups add up to the WINDOW ("daily" or "weekly") total."""
	usage = list(usage)
	tokens, usd = sum(r["fresh"] for r in usage), sum(r["est_usd"] for r in usage)
	if not tokens and not usd:
		return
	row = next((g for g in groups if g["group"] == "unattributed"), None)
	if row is None:
		row = {"group": "unattributed", "open": 0, "done": 0, "daily_tokens": 0, "weekly_tokens": 0, "daily_usd": 0.0, "weekly_usd": 0.0}
		groups.append(row)
	row[window + "_tokens"] += tokens
	row[window + "_usd"] = round(row[window + "_usd"] + usd, 2)


def _collect_hourly_tokens_24h(stats_rows, now=None, window_days=1, agent_rows=None, bucket_seconds=3600, usage_events=None, project_id=None):
	"""Return token buckets of BUCKET_SECONDS (default one hour; 900 = 15 min) for a trailing window, cached per range for dashboard refreshes."""
	now_ts = time.time() if now is None else float(now)
	window_days = max(1, int(window_days))
	bucket_seconds = max(60, int(bucket_seconds))
	hour_count = window_days * 86400 // bucket_seconds
	cache_key = window_days if bucket_seconds == 3600 else (window_days, bucket_seconds)
	if project_id:
		cache_key = (cache_key, project_id)
	end_hour = int(now_ts // bucket_seconds) * bucket_seconds
	start_hour = end_hour - (hour_count - 1) * bucket_seconds
	if usage_events is None:
		usage_events = _store_usage_events(start_hour)
	inputs_key = (len(stats_rows or ()), repr((stats_rows or [None])[-1]),
	              repr(sorted(stats_rows or [], key=lambda r: -float(r.get("fresh") or 0))[:1]), hash(usage_events))
	cache = _HOURLY_CACHE.get(cache_key)
	if now is None and cache and cache.get("key") == inputs_key and (now_ts - cache["ts"]) < 15.0:
		if agent_rows is not None:
			agent_rows.extend(cache.get("agents", []))
		return cache["data"]

	def _empty_buckets():
		"""Return one zeroed bucket per hour of the window, keyed by hour start epoch."""
		out = {}
		for i in range(hour_count):
			h = start_hour + i * bucket_seconds
			out[h] = {
				"epoch": h,
				"hour": time.strftime("%H:%M", time.localtime(h)),
				"iso": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(h)),
				"input": 0,
				"cache_creation": 0,
				"output": 0,
				"cache_read": 0,
				"fresh": 0,
				"requests": 0,
			}
		return out

	reg = _registry()
	by_prov = {"all": _empty_buckets()}
	for _p in reg.iter_providers():	# every provider with its own chart series (Provider.CHART_LABEL) is always present
		if _p.CHART_LABEL:
			by_prov[_p.NAME] = _empty_buckets()

	def _add(prov, ts_epoch, inp, cc, out, cr, reqs=1):
		"""Add one request's token counts to the hour bucket of `ts_epoch` for the provider and for "all"."""
		if ts_epoch is None:
			return
		h = int(ts_epoch // bucket_seconds) * bucket_seconds
		p = str(prov or reg.DEFAULT_PROVIDER).lower()
		if p not in by_prov:
			by_prov[p] = _empty_buckets()
		inp, cc, out, cr, reqs = int(inp or 0), int(cc or 0), int(out or 0), int(cr or 0), int(reqs or 0)
		for key in ("all", p):
			b = by_prov[key].get(h)
			if b is None:
				continue
			b["input"] += inp
			b["cache_creation"] += cc
			b["output"] += out
			b["cache_read"] += cr
			b["fresh"] += inp + cc + out
			b["requests"] += reqs

	for prov, (_mid, stamp, _sid, _cwd, _model, inp, cc, out, cr, _usd) in usage_events:
		if start_hour <= stamp <= now_ts:
			_add(prov, stamp, inp, cc, out, cr)

	_load_usage_rows()
	parsed_paths = set()
	contexts, launches, bindings = {}, {}, {}
	try:
		if getattr(M, "PROJECTS", None):
			keys = [project_id] if project_id else M.PROJECTS.rows
			sessions = [s for k in keys for s in P.discover_sessions(M.PROJECTS.folder(k))]
		else:
			sessions = P.discover_sessions(M.PROJECT)
	except Exception:
		sessions = []

	for s in sessions:
		s_prov = s.get("provider") or P.DEFAULT_PROVIDER
		for path, _kind in s.get("files") or []:
			try:
				if os.path.getmtime(path) < start_hour - 3600:
					continue
			except OSError:
				continue
			parsed_paths.add(os.path.abspath(path))
			fmt = P.detect_transcript_format(path)
			try:
				if not P.has_usage_lines(fmt):
					events = _parsed_events(path, fmt, lambda pth, f=fmt: P.parse_transcript(f, pth, include_agents=True))
					_agent_context(events, contexts, launches, bindings, s.get("sid", ""), s_prov)
					for ev in events:
						if ev.get("kind") == "request":
							_add(s_prov, _iso_to_utc_epoch(ev.get("ts")),
							     ev.get("input"), ev.get("cache_creation"),
							     ev.get("output"), ev.get("cache_read"), 1)
				else:
					for ts_epoch, inp, cc, out, cr in _claude_usage_rows(path, fmt):
						_add(s_prov, ts_epoch, inp, cc, out, cr, 1)
			except Exception:
				continue

	if not project_id:
		_evict_usage_rows({p for s in sessions for p, _k in (s.get("files") or [])})
	_save_usage_rows()

	# Fallback for stats_rows whose transcript file was not parsed on disk (e.g. synthetic fixtures or moved logs)
	for r in stats_rows or []:
		fp = r.get("file") or ""
		r_prov = r.get("provider") or P.DEFAULT_PROVIDER
		if r_prov not in by_prov:
			by_prov[r_prov] = _empty_buckets()
		if fp and os.path.abspath(fp) in parsed_paths:
			continue
		if fp and os.path.abspath(os.path.join(M.PROJECT, fp)) in parsed_paths:
			continue
		# 10.8.1: session-stats stores Claude rows relative to ~/.claude/projects/<mangled>/ ("<sid>.jsonl",
		# "<sid>/subagents/agent-x.jsonl"): such a row is the same transcript as a parsed path ending in it (no second count)
		if fp and not os.path.isabs(fp):
			tail = os.sep + os.path.normpath(fp)
			if any(p.endswith(tail) for p in parsed_paths):
				continue
		st_ep = _iso_to_utc_epoch(r.get("start"))
		if st_ep is None and r.get("start"):
			try:
				st_ep = float(M._utc_epoch(r.get("start")))
			except Exception:
				st_ep = None
		if st_ep is not None and st_ep >= start_hour:
			r_in = r.get("input")
			r_cc = r.get("cache_creation")
			r_out = r.get("output")
			if r_in is None and r_cc is None and r_out is None and r.get("fresh"):
				r_in = r.get("fresh")
			_add(r_prov, st_ep, r_in, r_cc, r_out, r.get("cache_read"), r.get("requests") or 1)

	ordered = {p: [bm[start_hour + i * bucket_seconds] for i in range(hour_count)] for p, bm in by_prov.items()}
	res = (ordered["all"], ordered)
	# Reuse the existing chart scan. Never copy prompt text into the snapshot or the cache.
	agents = [dict(row, kind="agent:" + launches.get(aid, "")) for aid, row in contexts.items()]
	for (parent, path), launch in bindings.items():
		child = contexts.get(launch["agent_id"], {})
		agents.append(dict(child, kind="agent_path", provider=launch.get("provider") or P.DEFAULT_PROVIDER, agent_id=launch["agent_id"],
		                   agent_path=path, parent=parent, start=launch.get("ts"),
		                   model=launch.get("model") or child.get("model"), effort=launch.get("effort") or child.get("effort")))
	if agent_rows is not None:
		agent_rows.extend(agents)
	if now is None:
		_HOURLY_CACHE[cache_key] = {"ts": now_ts, "key": inputs_key, "data": res, "agents": agents}
	return res


AGENT_OUTPUT_MAX_LINES = 200
AGENT_OUTPUT_MAX_BYTES = 65536
_AGENT_OUTPUT_READ_BYTES = 393216
_AGENT_OUTPUT_ARG_KEYS = ("file_path", "command", "pattern", "path", "description", "query", "url", "prompt", "name")


def _tail_bytes(path, nbytes):
	"""Return the last `nbytes` bytes of the file `path` as complete text lines; an unreadable file yields an empty list."""
	try:
		with open(path, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			raw = f.read()
	except OSError:
		return []
	lines = raw.decode("utf-8", "replace").splitlines()
	return lines[1:] if size > nbytes and lines else lines


def _clip(text, limit):
	"""Return `text` with whitespace runs collapsed to single spaces and cut to `limit` characters."""
	text = " ".join(str(text).split())
	return text if len(text) <= limit else text[:limit - 1] + "…"


def _tool_summary(name, args):
	"""Return a one-line summary `Name key-argument` of a tool call."""
	if isinstance(args, str):
		try:
			args = json.loads(args)
		except ValueError:
			return _clip(f"{name} {args}", 200)
	if isinstance(args, dict):
		for key in _AGENT_OUTPUT_ARG_KEYS:
			if args.get(key):
				return _clip(f"{name} {args[key]}", 200)
	return _clip(name or "tool", 200)


def _record_entries(rec):
	"""Return the log lines for one transcript record (the parts its provider names; a generic fallback for unknown shapes)."""
	if not isinstance(rec, dict):
		return []
	items = _registry().record_items(rec)
	if items is not None:
		out = []
		for kind, name, value in items:
			if kind == "text":
				out.append(f"[{name}] {_clip(value, 600)}")
			elif kind == "tool":
				out.append(f"[tool] {_tool_summary(name, value)}")
			else:
				out.append("[result] (empty)" if value is None else f"[result] {len(value)} chars: {_clip(value, 160)}")
		return out
	for key in ("content", "text", "response", "message", "output"):
		val = rec.get(key)
		if isinstance(val, str) and val.strip():
			return [f"[{str(rec.get('type') or 'event').lower()}] {_clip(val, 600)}"]
	return []


def agent_output_tail(transcript, status, max_lines=AGENT_OUTPUT_MAX_LINES, max_bytes=AGENT_OUTPUT_MAX_BYTES):
	"""Return {"lines": [...], "source": ..., "truncated": bool, "status_tail": [...]} with the newest activity of one sub-agent last.

	`transcript` is the agent's transcript path and `status` its status file path (either may be empty). Only the file tails are read.
	Each transcript record is summarised to one line (assistant text, tool call, tool result); the result is bounded to `max_lines`
	lines and `max_bytes` bytes of text. A transcript without readable records falls back to the status file tail."""
	entries = []
	if transcript and os.path.isfile(transcript):
		if transcript.endswith(".json"):
			entries = ["(this transcript format has no incremental tail; see the status file below)"]
		else:
			for raw in _tail_bytes(transcript, _AGENT_OUTPUT_READ_BYTES):
				try:
					rec = json.loads(raw)
				except ValueError:
					continue
				entries.extend(_record_entries(rec))
	status_tail = [_clip(l, 300) for l in _tail_bytes(status, 16384)[-40:]] if status and os.path.isfile(status) else []
	source = "transcript" if entries else ("status" if status_tail else "none")
	lines = entries if entries else status_tail
	truncated = len(lines) > max_lines
	lines = lines[-max_lines:]
	while lines and sum(len(l.encode("utf-8")) + 1 for l in lines) > max_bytes:
		lines = lines[1:]
		truncated = True
	return {"lines": lines, "source": source, "truncated": truncated, "status_tail": status_tail if entries else []}
