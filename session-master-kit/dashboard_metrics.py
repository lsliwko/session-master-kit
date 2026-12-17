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
		if getattr(M, "PROJECTS", None) and db_key in ("code.sqlite", "docs.sqlite"):
			# External index directories record the basename only.
			key = row.get("project_id", "home")
			db_key = ("rag/" if key == "home" else "rag/projects/%s/" % key) + db_key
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


def _guard_savings(project_id=None):
	"""Count each advisory once. Context overruns may overlap rereads, so never sum them as savings."""
	seen = set()
	totals = dict(reread=0, tip=0, context=0, priced=0, estimated=0, potential_tokens=0,
	              potential_usd=0.0)
	ledger = os.path.join(M.STATE, "guard-savings.jsonl")
	totals["ledger_present"] = os.path.isfile(ledger)
	for row in M._jsonl(ledger):
		if project_id and row.get("project_id") != project_id:
			continue
		guard, key = row.get("guard"), row.get("event_id")
		if guard not in ("reread", "tip", "context") or (key and key in seen):
			continue
		if key:
			seen.add(key)
		totals[guard] += 1
		for field in ("potential_tokens", "potential_usd"):
			totals[field] += row.get(field) or 0
		totals["estimated"] += bool(row.get("potential_tokens"))
		totals["priced"] += row.get("potential_usd") is not None
	if not totals["priced"] or totals["priced"] != totals["estimated"]:
		totals["potential_usd"] = None
	return totals


def _sqlite_status(db):
	"""Return the status of one database and a plain sentence for every reason behind it."""
	if db.get("error"):
		return "error", ["The database cannot be read: %s" % db["error"]]
	reasons = []
	if db["error_count"] > 0:
		reasons.append("%d of %d recorded queries failed. The list of recent queries shows which tool ran them."
			% (db["error_count"], db["query_count"]))
	if db["wasted_pct"] >= 25.0:
		reasons.append("%s%% of the file is unused space left by deleted rows (limit 25%%). "
			"This is harmless: SQLite fills it with new rows, and VACUUM makes the file smaller." % db["wasted_pct"])
	if db["wal_bytes"] > max(db["size_bytes"], 4 * 1024 * 1024):
		reasons.append("The write-ahead log is larger than the database. "
			"It shrinks when the programs that use the database close it; a process that keeps it open can hold it back.")
	return ("warn" if reasons else "ok"), reasons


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
			# Only project indexes are private. The coordination databases serve every registered folder.
			owner = None
			if os.path.basename(full) in ("code.sqlite", "docs.sqlite"):
				folder = os.path.normcase(os.path.realpath(os.path.dirname(full)))
				owner = next((k for k in M.PROJECTS.rows if folder == M.PROJECTS.index(k)), None)
				if owner is None and rel.startswith("rag/projects/"):
					owner = rel.split("/")[2]
			if project_id and owner and owner != project_id:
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
		d["status"], d["status_reasons"] = _sqlite_status(d)
		if getattr(M, "PROJECTS", None):
			d["project_id"] = owner
			d["shared"] = owner is None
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
	keys = {str(k) for k in (row.get("session"), row.get("session_id"), stem) if k}
	return keys | {re.sub(r"^rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-", "", key) for key in keys}


def _run_tasks(row, registration=None):
	"""Prefer explicit task links, then a job prefix or the first word of an agent description."""
	registration = registration or {}
	for item in (row, registration):
		tasks = M._submod("ledger").task_ids(item.get("tasks") or item.get("task"))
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
	reg = _registry()
	by_name, by_id, by_run, links = {}, {}, {}, {}
	for entry in M.read_procs():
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
		for run in M._jsonl(os.path.join(M.STATE, filename)):
			key, job = run.get("project_id", "home"), run.get("job")
			if job and run.get("session"):
				by_id[key, run["session"]] = dict(by_name.get((key, job), {}), agent=job,
				                                  provider=run.get("provider") or "gpt")
	identified = {(key, entry["agent"]) for (key, _), entry in by_id.items()}
	for row in ledger_rows:
		key = row.get("project_id", "home")
		entry = by_run.get((key, row.get("run_id"))) or by_name.get((key, row.get("agent")))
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
		entry = by_run.get((key, row.get("run_id"))) or next((by_id[key, aid] for aid in ids if (key, aid) in by_id), by_name.get((key, name)))
		if entry and entry.get("provider") and row.get("provider") and reg.canonical_provider(entry["provider"]) != reg.canonical_provider(row["provider"]):
			entry = None
		tasks = _run_tasks(row, entry)
		if entry or tasks or row.get("job") or row.get("agent") or row.get("agent_id"):
			links[id(row)] = dict(entry or {}, agent=(entry or {}).get("agent") or name, tasks=tasks, project_id=key)
	return links


def _master_sessions(stats_rows):
	"""Protect the current master and historical parent sessions from model/time matching."""
	reg = _registry()
	lock = M.read_lock() or {}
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
	reg = _registry()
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

	edges = []
	for lr in ledger_rows:
		finish = M._epoch(lr.get("time"))
		seconds = M._num(lr.get("seconds"))
		begin = None if finish is None else finish - max(0, seconds)
		model = _run_model(lr)
		jobs = set(map(str, links[id(lr)]["tasks"]))
		path = _transcript_key(lr.get("transcript_path") or lr.get("transcript") or lr.get("file"))
		sessions = _session_keys(lr)
		agent = str(lr.get("agent_id") or "")
		legacy_task = lr.get("from_stats") and re.fullmatch(r"t\d+", agent)
		named = by_job.get((lr.get("project_id", "home"), lr.get("agent")))
		pool = candidates if path or sessions or agent else named or by_model.get(model, ())
		for sr, start, end, sr_model, sr_jobs, sr_path, sr_agents, sr_sessions in pool:
			if sr.get("project_id", "home") != lr.get("project_id", "home"):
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
				elif legacy_task and agent[1:] in sr_jobs and model == sr_model and _stats_fresh(sr) == M._num(lr.get("tokens")):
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
		elif score[0] == 2 and _stats_fresh(sr) == M._num(lr.get("tokens")):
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


def token_totals(stats_rows, ledger_rows, project_id=None, lo=None, hi=None, window=None):
	"""Explain the token totals of the window [LO, HI) (epoch seconds, None = open) for PROJECT_ID (None = all projects).

	Used by the dashboard and by `report`, so both give the same numbers for the same filters.
	measured = transcripts that overlap the window, with their recorded tokens;
	estimated = token-ledger rows without a matching transcript (the number the agent reported);
	duplicates = ledger rows dropped because a transcript in the window already carries the run, grouped by the reason of the match;
	unassigned = the part of measured + estimated that no task owns (master sessions are listed apart).
	measured + estimated = total = assigned + unassigned. A ledger row matches one transcript at most; runs are never merged."""
	stats_rows = [r for r in stats_rows if project_id is None or r.get("project_id", "home") == project_id]
	ledger_rows = [r for r in ledger_rows if project_id is None or r.get("project_id", "home") == project_id]
	links = _run_links(stats_rows, ledger_rows)
	masters = _master_sessions(stats_rows)
	reasons = {}
	labels, matched = _match_token_runs(stats_rows, ledger_rows, links, masters, reasons)
	synthetic = _registry().synthetic_models()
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
		ts = M._epoch(row.get("time"))
		if ts is None or (lo is not None and ts < lo) or (hi is not None and ts >= hi):
			continue
		tokens = int(M._num(row.get("tokens")))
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
			key = (event.get("project_id", "home"), str(event.get("id")), int(M._num(event.get("tokens"))))
			unnamed.setdefault(key, []).append(i)
		else:
			key = (event.get("project_id", "home"), str(event["agent"]).partition(" handoff ")[0], str(event.get("id")))
			charges.setdefault(key, []).append(i)
			if key[2].isdigit():
				task_links.setdefault(key[:2], {})[int(key[2])] = None
	runs = [(r, labels[id(r)]) for r in stats_rows if id(r) in labels]
	runs.extend((None, links[id(r)]) for r in ledger_rows if id(r) not in ledger_matched and r.get("tokens") is not None)
	for sr, label in runs:
		name, project = label.get("agent") or "", label.get("project_id", "home")
		tasks = label.get("tasks") or task_links.get((project, name))
		if not tasks:
			continue
		if sr is None:
			start = end = M._epoch(label.get("time"))
			total = int(M._num(label.get("tokens")))
			usd = None
		else:
			start, end = _run_span(sr)
			total = _stats_fresh(sr)
			usd = _registry().estimate_usd(sr, M.CONFIG.get("pricing"))
			measured = sr.get("_native") or sr.get("_request_windows")
			if measured and window:
				part = measured[window[2]]
				total, usd = part["fresh"], part["est_usd"]
		if start is None:
			continue
		share, remainder = divmod(total, len(tasks))
		output_share, extra_output = divmod(int(M._num((sr or {}).get("output"))), len(tasks))
		for n, task in enumerate(tasks):
			key = (project, name, str(task))
			if key not in charges and re.search(r"-\d{8}$", name):
				key = (project, name[:-9], str(task))
			amount = share + (0 if n else remainder)
			indices = charges.pop(key, ())
			if not indices and amount:
				# Older task events can lack the job name. Consume only one equal charge during the run.
				pool = unnamed.get((project, str(task), amount), ())
				for i in pool:
					if start - 59 <= (M._epoch(events[i].get("ts")) or 0) <= end + 59:
						indices = [i]
						pool.remove(i)
						break
			for i in indices:
				result[i] = dict(events[i], tokens=0)
			if window and not (sr and (sr.get("_native") or sr.get("_request_windows"))) and (
					start >= window[1] or end < window[0]):
				continue
			stamp = max(start, window[0] + 1) if window else start
			event = dict(kind="t", event="tokens", id=task, project_id=project, agent=name,
			             model=(sr or {}).get("model") or label.get("model_id") or label.get("model"),
			             agent_kind=label.get("job_kind") or label.get("kind"), tokens=amount,
			             ts=datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).isoformat(timespec="seconds"))
			if usd is not None:
				event["_run_usd"] = usd / len(tasks)
				event["_run_output"] = output_share + (0 if n else extra_output)
			result.append(event)
	return result


def _task_events_with_run_seconds(events):
	"""Use per-invocation durations when a foreground run has a timestamped completion receipt."""
	runs = {}
	for filename in ("codex-runs.jsonl", "agent-runs.jsonl"):
		for row in M._jsonl(os.path.join(M.STATE, filename)):
			end = M._epoch(row.get("ended"))
			if end is not None and row.get("job") and row.get("seconds") is not None:
				runs.setdefault((row.get("project_id", "home"), row["job"]), []).append((end, row["seconds"]))
	used = {}
	spans = {}
	result = []
	for ev in events:
		if ev.get("kind") == "t" and ev.get("event") == "tokens" and ev.get("seconds") is not None and not ev.get("correction"):
			key = (ev.get("project_id", "home"), ev.get("agent"))
			end = M._epoch(ev.get("ts"))
			matches = [(stamp, sec) for stamp, sec in runs.get(key, ()) if end is not None and abs(end - stamp) < 180]
			if matches:
				stamp, sec = min(matches, key=lambda r: abs(end - r[0]))
				run = (*key, stamp, sec)
				tasks = used.setdefault(run, set())
				if ev["id"] not in tasks:
					split = int(ev.get("split") or 1)
					seconds = round(M._num(sec))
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
				seconds = round(M._num(sec))
				share, remainder = divmod(seconds, first[1])
				result.append(dict(kind="t", event="tokens", id=task, project_id=project, agent=job,
				                   seconds=share + (0 if tasks else remainder), total_seconds=seconds,
				                   ts=datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).isoformat(timespec="seconds")))
				tasks.add(task)
	return result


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
			start = _run_span(row)[0]
			measured = {}
			for window, duration in (("24h", 86400), ("7d", 7 * 86400)):
				present = start is not None and now - duration <= start <= now
				measured[window] = dict(
					fresh=_stats_fresh(row) if present else 0, total_in=int(M._num(row.get("total_in"))) if present else 0,
					est_usd=_registry().estimate_usd(row, M.CONFIG.get("pricing")) if present else 0.0, sessions=int(present))
			result.append(dict(row, _request_windows=measured))
	result.extend(row for path, row in request_windows.items() if path not in claimed)
	return result


def _collect_window_breakdowns(stats_rows, project_id=None, ledger_rows=None, events=None, now=None):
	"""Build daily (24h) and weekly (7d) token usage splits by task group (category) and agent."""
	now = time.time() if now is None else now
	day_lo, week_lo, hi = now - 86400, now - 7 * 86400, now + 60

	if ledger_rows is None:
		ledger_rows = list(M._jsonl(M.LEDGER))
	if project_id:
		ledger_rows = [r for r in ledger_rows if r.get("project_id") == project_id]
	links = _run_links(stats_rows, ledger_rows)
	masters = _master_sessions(stats_rows)
	stats_label, ledger_matched = _match_token_runs(stats_rows, ledger_rows, links, masters)
	evs = events if events is not None else (M.ledger_events(False) if os.path.exists(M.ledger_path()) else [])
	if project_id:
		evs = [r for r in evs if r.get("project_id", "home") == project_id]
	transcripts = [r for r in stats_rows if not (r.get("_native") or r.get("_request_windows"))]
	providers = {}

	def provider_usage(provider, window, tokens, usd, sessions):
		"""Accumulate the same measured usage for the Providers panel and local budgets."""
		if not provider or provider == "?":
			return
		values = providers.setdefault(provider, {})
		for key, amount in (("tokens_" + window, tokens), ("usd_" + window, usd)):
			values[key] = values.get(key, 0) + amount
		if window == "7d":
			values["sessions_7d"] = values.get("sessions_7d", 0) + sessions

	def breakdown(lo, window):
		"""Credit named jobs first, then master sessions up to the remaining measured usage."""
		events = _task_events_with_run_tokens(evs, ledger_rows, ledger_matched, stats_rows, stats_label, links, (lo, hi, window))
		sec, _, totals = M.report_data(lo, hi, overlap=True, events=events, stats_rows=transcripts)
		split = sec["provider"]
		for provider, tokens in split["tokens"].items():
			provider_usage(provider, window, tokens, split["usd"].get(provider, 0.0), split["count"].get(provider, 0))
		master_tokens, master_usd = 0, 0.0
		for row in stats_rows:
			measured = row.get("_native") or row.get("_request_windows")
			if measured:
				part = measured[window]
				for field, key in (("fresh", "fresh"), ("in", "total_in"), ("est_usd", "est_usd")):
					totals[field] += part[key]
				kind = "reviews" if row.get("kind") == "review" else ("sessions" if row.get("kind") == "session" else "agents")
				totals[kind] += part["sessions"]
				tokens, usd = part["fresh"], part["est_usd"]
				provider_usage(row.get("provider") or _registry().DEFAULT_PROVIDER, window, tokens, usd, part["sessions"])
			else:
				if row.get("kind") != "session":
					continue
				start, end = _run_span(row)
				if start is None or start >= hi or end < lo:
					continue
				tokens, usd = _stats_fresh(row), _registry().estimate_usd(row, M.CONFIG.get("pricing"))
			if id(row) in masters and id(row) not in stats_label:
				master_tokens += tokens
				master_usd += usd
		return sec, totals, master_tokens, master_usd

	sec_day, ov_day, day_master, day_cost = breakdown(day_lo, "24h")
	sec_week, ov_week, week_master, week_cost = breakdown(week_lo, "7d")
	ledger_fallback = []
	for row in ledger_rows:
		ts = M._epoch(row.get("time"))
		if id(row) in ledger_matched or ts is None or ts >= hi:
			continue
		tokens = int(M._num(row.get("tokens")))
		model = row.get("model_id") or row.get("model")
		provider = _registry().canonical_provider(row.get("provider"))
		if provider in ("", "?"):
			provider = _registry().infer_provider_from_model(model) or "unknown"
		cost = _registry().estimate_usd({"model": model, "input": tokens}, M.CONFIG.get("pricing"))
		if tokens and week_lo <= ts <= now:
			ledger_fallback.append(dict(start=datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(),
			                            model=model, provider=provider or "unknown", input=tokens, requests=0,
			                            project_id=row.get("project_id", "home")))
		for lo, totals, window in ((day_lo, ov_day, "24h"), (week_lo, ov_week, "7d")):
			if lo <= ts <= now:
				totals["fresh"] += tokens
				totals["agents"] += 1
				totals["est_usd"] += cost
				provider_usage(provider, window, tokens, cost, 0)

	for section, totals, tokens, usd in ((sec_day, ov_day, day_master, day_cost), (sec_week, ov_week, week_master, week_cost)):
		for field, amount, limit in (("tokens", tokens, totals["fresh"]), ("usd", usd, totals["est_usd"])):
			values = section["category"][field]
			if amount:
				values["master"] = values.get("master", 0) + min(amount, max(0, limit - sum(values.values())))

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
		measured = r.get("_native") or r.get("_request_windows")
		if measured:
			return bool(measured["24h" if lo == day_lo else "7d"]["sessions"])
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
		measured = r.get("_native") or r.get("_request_windows")
		fresh = measured["7d"]["fresh"] if measured else _stats_fresh(r)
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
		prov = r.get("provider") or _registry().DEFAULT_PROVIDER
		kind = r.get("kind") or "session"
		model = r.get("model") or ""
		if model in _registry().synthetic_models():	# API error / interrupted turn: not a model request
			continue
		kind_short = _registry().MODEL_SUFFIX_RE.sub("", str(kind))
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
		"by_task_group": by_task_group,
		"by_provider": providers,
		"ledger_fallback": ledger_fallback,
		"by_agent": by_agent,
		"by_agent_over_window": {"daily": over_window["daily_tokens"], "weekly": over_window["weekly_tokens"]},
		"token_totals": {"daily": token_totals(stats_rows, ledger_rows, project_id, day_lo, hi, "24h"),
		                 "weekly": token_totals(stats_rows, ledger_rows, project_id, week_lo, hi, "7d")},
	}


_HOURLY_CACHE = {}
_USAGE_ROWS_CACHE = {}	# transcript path -> {"ino", "offset", "rows": {message id: (epoch, in, cache_creation, out, cache_read, model)}}
_USAGE_ROWS_LOCK = threading.Lock()
_USAGE_DISK = {"path": None, "saved_at": 0.0, "dirty": False}	# the copy of _USAGE_ROWS_CACHE in the state folder: loaded once per process
_USAGE_DISK_VERSION = 2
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
			if any(len(row) != 6 for ent in loaded.values() for row in ent["rows"].values()):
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
			for mid, ts, inp, cc, out, cr, model in _registry().provider_of_format(fmt).usage_rows(fmt, data[:end + 1].splitlines()):
				if mid not in rows:
					rows[mid] = (_iso_to_utc_epoch(ts), inp, cc, out, cr, model)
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
			fresh_in = sum(int(ev.get(k) or 0) for k in ("input", "cache_creation"))
			row["last_context"] = fresh_in + int(ev.get("cache_read") or 0)
			row["peak_context"] = max(row.get("peak_context", 0), row["last_context"])
			row["requests"] = row.get("requests", 0) + 1
			row["total_in"] = row.get("total_in", 0) + row["last_context"]
			row["output"] = row.get("output", 0) + int(ev.get("output") or 0)
			row["fresh"] = row.get("fresh", 0) + fresh_in + int(ev.get("output") or 0)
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


def _unique_usage_events(stats_rows, events):
	"""Keep native messages only for sessions without a transcript in the same provider and project."""
	known = set()
	for row in stats_rows:
		if row.get("kind") == "session" and row.get("model") not in _registry().synthetic_models():
			for key in _session_keys(row, _transcript_key(row.get("file")).rsplit("/", 1)[-1]):
				known.add((row.get("project_id", "home"), _registry().canonical_provider(row.get("provider")), key))
	return tuple((provider, row) for provider, row in events
	             if (_usage_project(row), provider, row[2]) not in known)


def _project_usage(stats_rows, usage_events):
	"""Partition inputs before aggregation. Only the combined view uses the unlinked partition."""
	events = M.ledger_events(False) if os.path.exists(M.ledger_path()) else []
	tasks = {str(e.get("id")): e.get("project_id") for e in events if e.get("kind") == "t"}
	registry = M.PROJECTS
	jobs, ids = {}, {}

	def unique(table, key, owner):
		"""Remember conflicts instead of picking the last project to use a name."""
		if key and owner:
			if table.setdefault(key, owner) != owner:
				table[key] = None

	def identities(row):
		"""Child transcripts inherit the parent session field, so only use their own IDs."""
		path = _transcript_key(row.get("file") or row.get("transcript_path") or row.get("transcript"))
		keys = {row.get("agent_id"), row.get("run_id"), _registry().transcript_agent_id(path)}
		if not str(row.get("kind")).startswith("agent:") and row.get("kind") != "agent":
			keys.update(_session_keys(row, path.rsplit("/", 1)[-1]))
		return keys - {None, ""}

	def resolve(row):
		"""Use the recorded owner, a unique host/job link, a task link or the working directory."""
		if row.get("project_id"):
			return row["project_id"]
		known = {ids[k] for k in identities(row) if k in ids}
		if known:
			return next(iter(known)) if len(known) == 1 else None
		name = row.get("agent") or row.get("job") or str(row.get("kind")).partition("agent:")[2].partition(":")[0]
		owners = {tasks[str(n)] for n in _run_tasks(row) if str(n) in tasks}
		if owners:
			return next(iter(owners)) if len(owners) == 1 else None
		cwd = row.get("cwd")
		return jobs.get(name) or (registry.of(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None)

	ledger = M._jsonl(M.LEDGER)
	procs = _registry().PC.state_files().read_json(os.path.join(M.STATE, "procs.json"), default=[], kind=list)
	history = [r for filename in ("agent-runs.jsonl", "codex-runs.jsonl") for r in M._jsonl(os.path.join(M.STATE, filename))]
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
			stem = _transcript_key(row["file"]).rsplit("/", 1)[-1]
			owners[row.get("provider") or _registry().DEFAULT_PROVIDER, stem] = owner
		parts.get(owner, parts[None])["stats"].append(dict(row, project_id=owner))
	copies = _registry().PC.state_files().read_json(os.path.join(M.STATE, "copies.json"), default={}, kind=dict)
	folders = {}
	for provider, row in usage_events:
		cwd = row[3]
		if cwd not in folders:
			folders[cwd] = registry.of(cwd)
			if not folders[cwd]:
				for job, entry in copies.items():
					if isinstance(entry, dict) and entry.get("path") and _registry().cwd_belongs(cwd, entry["path"]):
						folders[cwd] = entry.get("project_id") or jobs.get(job) or (registry.of(entry["source"]) if entry.get("source") else None)
						break
		owner = ids.get(row[2], folders[cwd])
		parts.get(owner, parts[None])["native"].append((provider, row))
	return parts, events, owners


def _project_windows(parts, events, pricing, project_id=None, request_windows=None, now=None):
	"""Reconcile transcripts and ledger rows under the same identities in All and individual views."""
	keys = [project_id] if project_id else parts
	rows = [row for key in keys for row in parts[key]["stats"]]
	if request_windows is not None:
		rows = _with_request_windows(rows, request_windows, now)
	ledger = [row for key in keys for row in parts[key]["ledger"]]
	for key in keys:
		if parts[key]["native"]:
			rows.extend(_native_runs(parts[key]["native"], pricing, key, now=now))
	return _collect_window_breakdowns(rows, project_id=project_id, ledger_rows=ledger, events=events, now=now)


def _usage_project(row):
	"""Resolve a native message's working directory as in the project dashboard."""
	return M.PROJECTS.of(row[3]) if getattr(M, "PROJECTS", None) else "home"


def _native_runs(events, pricing, project_id="", now=None):
	"""Represent each provider session once for job matching, keeping exact message totals per window."""
	sessions = {}
	for provider, row in events:
		owner = _usage_project(row) if project_id == "" else project_id
		sessions.setdefault((owner, provider, row[2]), []).append((provider, row))
	now = time.time() if now is None else now
	runs = []
	for (project, provider, sid), items in sessions.items():
		totals = _store_usage_totals(items, pricing, now)
		empty = dict(fresh=0, est_usd=0.0, total_in=0, sessions=0)
		parts = {w: totals[w].get(provider, empty) for w in ("24h", "7d")}
		start = min(row[1] for _, row in items)
		end = max(row[1] for _, row in items)
		runs.append(dict(project_id=project, provider=provider, session=sid, kind="session", model=items[-1][1][4],
		                 start=time.strftime("%Y-%m-%dT%H:%M", time.gmtime(start)), duration_s=end - start + 59,
		                 fresh=parts["7d"]["fresh"], _native=parts))
	return runs


def _collect_hourly_tokens_24h(stats_rows, now=None, window_days=1, agent_rows=None, bucket_seconds=3600, usage_events=None, project_id=None, owners=None, request_windows=None, rolling_series=None):
	"""Return token buckets of BUCKET_SECONDS (default one hour; 900 = 15 min) for a trailing window, cached per range for dashboard refreshes."""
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
		usage_events = _store_usage_events(start_hour)
	pricing = getattr(globals().get("M"), "CONFIG", {}).get("pricing")
	inputs_key = (len(stats_rows or ()), repr((stats_rows or [None])[-1]),
	              repr(sorted(stats_rows or [], key=lambda r: -float(r.get("fresh") or 0))[:1]), hash(usage_events), hash(tuple((owners or {}).items())),
	              request_windows is not None, rolling_series is not None, repr(pricing))
	cache = _HOURLY_CACHE.get(cache_key)
	if now is None and cache and cache.get("key") == inputs_key and (now_ts - cache["ts"]) < 15.0:
		if agent_rows is not None:
			agent_rows.extend(cache.get("agents", []))
		if request_windows is not None:
			request_windows.update(cache["window_rows"])
		if rolling_series is not None:
			rolling_series.update(cache["rolling_series"])
		return cache["data"]

	reg = _registry()
	rates = {}
	cuts = (("24h", now_ts - 86400), ("7d", now_ts - 7 * 86400))
	window_rows = {}
	charts = {"main": (cutoff, bucket_seconds, {})}
	if rolling_series is not None:
		charts.update({"24h": (cuts[0][1], 900, {}), "7d": (cuts[1][1], 3600, {})})
	labels = ["all"] + [provider.NAME for provider in reg.iter_providers() if provider.CHART_LABEL]
	for lo, step, chart in charts.values():
		chart.update({provider: _chart_buckets(lo, now_ts, step) for provider in labels})

	def _add(prov, ts_epoch, inp, cc, out, cr, reqs=1, model=None, measured=None):
		"""Add one request's token counts to the hour bucket of `ts_epoch` for the provider and for "all"."""
		if ts_epoch is None or not cutoff <= ts_epoch <= now_ts:
			return
		p = str(prov or reg.DEFAULT_PROVIDER).lower()
		inp, cc, out, cr, reqs = int(inp or 0), int(cc or 0), int(out or 0), int(cr or 0), int(reqs or 0)
		if measured is not None and ts_epoch >= cuts[-1][1]:
			if model not in rates:
				rates[model] = reg.model_rates(model, pricing) or (0, 0, 0, 0)
			r_in, r_cr, r_cc, r_out = rates[model]
			cost = (inp * r_in + cr * r_cr + cc * r_cc + out * r_out) / 1_000_000
			for key, lo in cuts:
				if ts_epoch >= lo:
					part = measured[key]
					part["fresh"] += inp + cc + out
					part["total_in"] += inp + cc + cr
					part["est_usd"] += cost
					part["sessions"] = 1
		for lo, step, chart in charts.values():
			if ts_epoch < lo:
				continue
			if p not in chart:
				chart[p] = _chart_buckets(lo, now_ts, step)
			h = int(ts_epoch // step) * step
			for key in ("all", p):
				b = chart[key][h]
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
			# Sub-agents can write their transcripts under a different project's master.
			sessions = [dict(s, project_id=k) for k in M.PROJECTS.rows for s in P.discover_sessions(M.PROJECTS.folder(k))]
		else:
			sessions = P.discover_sessions(M.PROJECT)
	except Exception:
		sessions = []

	for s in sessions:
		s_prov = s.get("provider") or P.DEFAULT_PROVIDER
		for path, kind in s.get("files") or []:
			if project_id:
				stem = _transcript_key(path).rsplit("/", 1)[-1]
				if (owners or {}).get((s_prov, stem), s.get("project_id")) != project_id:
					continue
			if os.path.abspath(path) in parsed_paths:
				continue
			try:
				if os.path.getmtime(path) < start_hour - 3600:
					continue
			except OSError:
				continue
			fmt = P.detect_transcript_format(path)
			measured = None if request_windows is None else {
				key: dict(fresh=0, total_in=0, est_usd=0.0, sessions=0) for key, _ in cuts}
			try:
				if not P.has_usage_lines(fmt):
					events = _parsed_events(path, fmt, lambda pth, f=fmt: P.parse_transcript(f, pth, include_agents=True))
					_agent_context(events, contexts, launches, bindings, s.get("sid", ""), s_prov)
					for ev in events:
						if ev.get("kind") == "request":
							_add(s_prov, _iso_to_utc_epoch(ev.get("ts")),
							     ev.get("input"), ev.get("cache_creation"),
							     ev.get("output"), ev.get("cache_read"), model=ev.get("model"), measured=measured)
				else:
					for ts_epoch, inp, cc, out, cr, *models in _claude_usage_rows(path, fmt):
						_add(s_prov, ts_epoch, inp, cc, out, cr, model=models[0] if models else None, measured=measured)
			except Exception:
				continue
			parsed_paths.add(os.path.abspath(path))
			if measured is not None:
				window_rows[os.path.abspath(path)] = dict(provider=s_prov, kind=kind, file=os.path.abspath(path),
				                                          session=s.get("sid"), project_id=s.get("project_id", "home"),
				                                          start=time.strftime("%Y-%m-%dT%H:%M", time.gmtime(os.path.getmtime(path))),
				                                          _request_windows=measured)

	if not project_id:
		_evict_usage_rows({p for s in sessions for p, _k in (s.get("files") or [])})
	_save_usage_rows()

	# Fallback for stats_rows whose transcript file was not parsed on disk (e.g. synthetic fixtures or moved logs)
	for r in stats_rows or []:
		fp = r.get("file") or ""
		r_prov = r.get("provider") or P.DEFAULT_PROVIDER
		for lo, step, chart in charts.values():
			if r_prov not in chart:
				chart[r_prov] = _chart_buckets(lo, now_ts, step)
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
			_add(r_prov, st_ep, r_in, r_cc, r_out, r.get("cache_read"), r["requests"] if "requests" in r else 1)

	ordered = {p: list(buckets.values()) for p, buckets in charts["main"][2].items()}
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
	if request_windows is not None:
		request_windows.update(window_rows)
	rolling = {}
	if rolling_series is not None:
		rolling = {key: {p: list(buckets.values()) for p, buckets in charts[key][2].items()}
		           for key in ("24h", "7d")}
		rolling.update(now=now_ts)
		rolling_series.update(rolling)
	if now is None:
		_HOURLY_CACHE[cache_key] = {"ts": now_ts, "key": inputs_key, "data": res, "agents": agents,
		                          "window_rows": window_rows, "rolling_series": rolling}
	return res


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
	result = {provider: [dict(bucket) for bucket in buckets] for provider, buckets in series.items()}
	origin = result["all"][0]["epoch"]
	for row in rows:
		stamp = _iso_to_utc_epoch(row.get("start"))
		if stamp is None or not now - period <= stamp <= now:
			continue
		provider = row["provider"]
		if provider not in result:
			result[provider] = list(_chart_buckets(now - period, now, step).values())
		index = (int(stamp // step) * step - origin) // step
		for key in ("all", provider):
			result[key][index]["input"] += row["input"]
			result[key][index]["fresh"] += row["input"]
	return result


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
