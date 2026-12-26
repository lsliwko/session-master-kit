"""Metrics: SQLite databases of the project, guard savings and their statistics."""
import os
import re
import sqlite3
import threading
import time
from collections import deque

from smk.base import reuse
from smk.base import timefmt
from smk.base.errors import KitError
from smk.base.platform_compat import RAG_READ_WINDOW
from smk.dashboard import shared
from smk.ledger import store
from smk.project import folders
from smk.search import paths


def _registry():
	"""Return the providers registry of the project."""
	return shared.P


_SQLITE_INSPECT_CACHE = {}
_SQLITE_PROBE_HISTORY = {}
_SQLITE_RECOUNT_S = 120.0


def _sqlite_metrics_path():
	"""Path of the SQLite query-metrics JSONL in the state folder."""
	return os.path.join(shared.M.STATE, "sqlite-metrics.jsonl")


def _percentile(vals, pct):
	"""Nearest-rank percentile of a list of numbers; None for an empty list."""
	if not vals:
		return None
	s = sorted(vals)
	idx = int(round((pct / 100.0) * (len(s) - 1)))
	idx = max(0, min(len(s) - 1, idx))
	return float(s[idx])


def _read_sqlite_metrics(project_id=None):
	"""Read recorded SQLite query metrics from .state/sqlite-metrics.jsonl grouped by DB key; kept while the file is unchanged."""
	path = _sqlite_metrics_path()
	return reuse.kept(("sqlite-metrics", path, project_id), (reuse.stamp(path), bool(getattr(shared.M, "PROJECTS", None))),
	                  lambda: _sum_sqlite_metrics(project_id))


def _sum_sqlite_metrics(project_id):
	"""The grouping behind _read_sqlite_metrics()."""
	by_db = {}
	rag_reads = {}
	all_ms = []
	total_errors = 0
	metric_rows = 0
	for row in shared.reporting.jsonl(_sqlite_metrics_path()):
		if not isinstance(row, dict):
			continue
		if project_id and row.get("project_id", "home") != project_id:
			continue
		db_key = _registry().PC.posix_path(str(row.get("db") or ""))
		if db_key.startswith("./"):
			db_key = db_key[2:]  # preserve dot-prefixed folders such as .cache/
		if getattr(shared.M, "PROJECTS", None) and db_key in ("code.sqlite", "docs.sqlite"):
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
			"time": timefmt.format_local(ts_f) if ts_f > 0 else "",
			"tool": str(row.get("tool") or ""),
			"op": str(row.get("op") or "query"),
			"ms": round(ms, 3),
			"ok": ok,
		}
		# Result counts measure search yield, not SQLite's internal pager-cache hit rate.
		try:
			result_count = max(0, int(row["result_count"]))
		except (KeyError, TypeError, ValueError, OverflowError):
			result_count = None
		tool = rec["tool"]
		index = row.get("index")
		if ok and tool in ("doc-search", "code-search") and (result_count is not None or isinstance(index, dict)):
			name = tool + {"mcp": " via MCP", "http": " via REST API"}.get(row.get("via"), "")
			if name not in rag_reads:
				rag_reads[name] = {
					"reads": deque(maxlen=RAG_READ_WINDOW),
					"checks": 0, "reused": 0, "changed": 0, "removed": 0, "last_check": "", "last_refresh": "",
				}
			stats = rag_reads[name]
			if result_count is not None:
				rec["result_count"] = result_count
				stats["reads"].append((ms, result_count))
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
	for stats in rag_reads.values():
		reads = stats.pop("reads")
		stats["read_count"] = len(reads)
		stats["matched_reads"] = sum(count > 0 for _, count in reads)
		stats["empty_reads"] = len(reads) - stats["matched_reads"]
		stats["result_rows"] = sum(count for _, count in reads)
		stats["ms"] = [ms for ms, _ in reads]
	return by_db, all_ms, total_errors, rag_reads, metric_rows


_DISCOVER_CACHE = {}	# one (state folder, search index folder) -> (completed at, [(name, path)])
_DISCOVER_LOCK = threading.Lock()
_DISCOVER_RUNNING = {}
_DISCOVER_ASYNC = False
_DISCOVER_TTL_S = 30.0	# the folder walk is the cost of a snapshot; a new database shows up within this time (sizes and rows stay live)


def _configured_sqlite_files():
	"""Map exact index and cache paths to panel names and owners, including files outside state."""
	m = shared.M
	projects = getattr(m, "PROJECTS", None)
	rag = folders.index_folder(m.PROJECT, m.STATE)
	files = {}
	for key in projects.rows if projects else ("home",):
		folder = projects.index(key) if projects else rag
		for kind, path in paths.indexes(m.PROJECT, m.CONFIG, rag, projects, key).items():
			name = paths.metric_name(path, m.STATE, kind, folder)
			if projects and "/" not in name:
				name = ("rag/" if key == "home" else "rag/projects/%s/" % key) + name
			files[os.path.normcase(os.path.realpath(path))] = (name, path, key)
	cache = paths.embedding(m.PROJECT, m.CONFIG, m.STATE)
	files[os.path.normcase(os.path.realpath(cache))] = (paths.metric_name(cache, m.STATE, "helper"), cache, None)
	ledger = _ledger_database()
	if ledger:
		name = paths.metric_name(ledger, m.STATE, "helper")
		files[os.path.normcase(os.path.realpath(ledger))] = (name.replace("helper/", "ledger/", 1), ledger, None)
	return files


def _ledger_database():
	"""The database of the ledger (smk/ledger/store.py), or None without one."""
	try:
		return store.revisions.database_for(shared.ledger.ledger_path())
	except (KitError, OSError, AttributeError):
		return None


def _describe(rel, full, used):
	"""The plain name of the database file FULL (panel name REL), its path relative to the project it lies in, and whether it is a
	leftover: a file the kit does not use (USED False) outside the .smk/db folder of every project."""
	m = shared.M
	projects = getattr(m, "PROJECTS", None)
	roots = [r["folder"] for r in projects.rows.values() if r.get("folder")] if projects else [m.PROJECT]
	places = [p for root in roots for p in (root, folders.main_checkout(root)) if p]
	real = os.path.normcase(os.path.realpath(full))
	base = os.path.basename(full)
	label = {"code.sqlite": "Code search", "docs.sqlite": "Docs search", "helper-embed.sqlite": "Embeddings"}.get(base, base)
	if used and re.fullmatch(r"(?:.*/)?[0-9a-f]{16}\.sqlite", rel):
		label = "Ledger"
	elif used and rel.startswith("helper/"):
		label = "Embeddings"
	shown, inside_db = rel, False
	for root in places:
		top = os.path.normcase(os.path.realpath(root))
		if not real.startswith(top + os.sep):
			continue
		shown = os.path.relpath(os.path.realpath(full), os.path.realpath(root)).replace(os.sep, "/")
		inside_db = inside_db or real.startswith(os.path.join(top, folders.TEMP, folders.DATABASES) + os.sep)
	return {"label": label, "rel_path": shown, "leftover": not (used or inside_db)}


class _DatabaseFiles(list):
	"""Database paths and whether nested discovery was pending when these paths were read."""
	pending = False


def _refresh_databases(key, done):
	"""Publish one complete directory walk, timing the next refresh from completion."""
	try:
		paths = _walk_sqlite_dbs()
		with _DISCOVER_LOCK:
			_DISCOVER_CACHE.clear()
			_DISCOVER_CACHE[key] = (time.monotonic(), paths)
	finally:
		with _DISCOVER_LOCK:
			_DISCOVER_RUNNING.pop(key, None)
			done.set()


def _discover_sqlite_dbs():
	"""The server can reuse a previous walk while refreshing it. One-shot reports wait for the full list."""
	key = (shared.M.STATE, _registry().env_rag_dir())
	with _DISCOVER_LOCK:
		hit = _DISCOVER_CACHE.get(key)
		done = _DISCOVER_RUNNING.get(key)
		start = done is None and (not hit or time.monotonic() - hit[0] >= _DISCOVER_TTL_S)
		if start:
			done = _DISCOVER_RUNNING[key] = threading.Event()
	if start:
		if _DISCOVER_ASYNC:
			threading.Thread(target=_refresh_databases, args=(key, done), daemon=True).start()
		else:
			_refresh_databases(key, done)
	if done is not None and (not hit or not _DISCOVER_ASYNC):
		done.wait(0.1 if _DISCOVER_ASYNC else None)
	with _DISCOVER_LOCK:
		previous = _DISCOVER_CACHE.get(key, (None, []))[1]
		pending = key in _DISCOVER_RUNNING
	# State files change frequently. Check top-level additions immediately without invalidating the recursive walk.
	known = {path: name for name, path in previous if os.path.isfile(path)}
	known.update((path, name) for name, path in _walk_sqlite_dbs(shallow=True))
	# Never walk a configured file's parent. It can hold unrelated databases.
	files = _configured_sqlite_files()
	named = {name for name, _, _ in files.values()}	# a file left in an older place does not appear under the same name
	found = _DatabaseFiles((name, path) for path, name in known.items()
	                       if name not in named and os.path.normcase(os.path.realpath(path)) not in files)
	found.pending = pending
	found.extend((name, path) for name, path, _ in files.values() if os.path.isfile(path))
	return found


def _is_database(path):
	"""True when the file PATH starts with the header of an SQLite database."""
	try:
		with open(path, "rb") as f:
			return f.read(16) == b"SQLite format 3\0"
	except OSError:
		return False


def _walk_sqlite_dbs(shallow=False):
	"""Walk M.STATE (and the external search index folder) for SQLite database files: ending `.sqlite` and the SQLite header."""
	found = []
	seen = set()
	roots = [shared.M.STATE]
	rag_env = _registry().env_rag_dir()
	if rag_env and os.path.isdir(rag_env):
		roots.append(os.path.abspath(rag_env))
	for root in roots:
		if not root or not os.path.isdir(root):
			continue
		for dirpath, dirnames, filenames in os.walk(root):
			dirnames[:] = [] if shallow else sorted(d for d in dirnames if not d.startswith(".git") and not (dirpath == root and d in ("agents", "copies", store.STORE_DIR)))	# agent working copies and ledger indexes are not listed
			for fn in sorted(filenames):
				if not fn.lower().endswith(".sqlite"):
					continue
				full = os.path.abspath(os.path.join(dirpath, fn))
				if full in seen or not _is_database(full):
					continue
				seen.add(full)
				try:
					rel = _registry().PC.posix_path(os.path.relpath(full, shared.M.STATE))
					if rel.startswith(".."):
						rel = os.path.basename(full)
				except Exception:
					rel = fn
				if getattr(shared.M, "PROJECTS", None) and root != shared.M.STATE:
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
		conn = sqlite3.connect(shared.P.sqlite_ro_uri(full), uri=True, timeout=1.0)	# 10.8.1: percent-encoded file URI
		conn.execute("PRAGMA query_only = ON")
		tp0 = time.perf_counter()
		conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
		probe_ms = round((time.perf_counter() - tp0) * 1000.0, 3)

		# Row counts are recomputed when the files changed, but at most every _SQLITE_RECOUNT_S seconds while a WAL keeps changing.
		if cached and (
				cached.get("cache_key") == cache_key or time.time() - cached.get("at", 0.0) < _SQLITE_RECOUNT_S):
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
			count_error = ""	# a table that cannot be counted is no empty table: the database shows the error
			for n, t, _s in objs:
				if t != "table" or n.startswith("sqlite_") or n in shadow or n in fts_bases:
					continue
				esc_n = n.replace('"', '""')
				try:
					cnt = int(conn.execute(f'SELECT count(*) FROM "{esc_n}"').fetchone()[0])
				except Exception as exc:
					cnt = None	# unknown, never 0
					count_error = count_error or 'cannot count the rows of "%s": %s' % (n, exc)
				tables.append({"name": n, "rows": cnt})
				total_rows += cnt or 0
			tables.sort(key=lambda r: (-(r["rows"] or 0), r["name"]))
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
				"error": count_error,
			}
			if count_error:	# a failed inspection is retried on the next read, even when the files are unchanged
				_SQLITE_INSPECT_CACHE.pop(full, None)
			else:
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
		"mtime": timefmt.format_local(mtime_epoch) if mtime_epoch > 0 else "",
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
	ledger = os.path.join(shared.M.STATE, "guard-savings.jsonl")
	totals["ledger_present"] = os.path.isfile(ledger)
	for row in shared.reporting.jsonl(ledger):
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


def _missing_projects(project_id=None):
	"""Keys of the registered projects whose folder does not exist, of PROJECT_ID only when it is given."""
	projects = getattr(shared.M, "PROJECTS", None)
	return [k for k, row in projects.rows.items() if project_id in (None, k) and not os.path.isdir(row["folder"])] if projects else []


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
	configured = _configured_sqlite_files()
	files = _discover_sqlite_dbs()
	for rel, full in files:
		if getattr(shared.M, "PROJECTS", None):
			# Only project indexes are private. The coordination databases serve every registered folder.
			entry = configured.get(os.path.normcase(os.path.realpath(full)))
			owner = entry[2] if entry else None
			if not entry and os.path.basename(full) in ("code.sqlite", "docs.sqlite"):
				folder = os.path.normcase(os.path.realpath(os.path.dirname(full)))
				owner = next((k for k in shared.M.PROJECTS.rows if folder == shared.M.PROJECTS.index(k)), None)
				if owner is None and rel.startswith("rag/projects/"):
					owner = rel.split("/")[2]
			if project_id and owner and owner != project_id:
				continue
		d = _inspect_sqlite_db(rel, full)
		if "size_bytes" not in d:	# the file vanished between discovery and inspection
			continue
		m = metrics_by_db.get(rel)
		if not m and not getattr(shared.M, "PROJECTS", None) and not rel.startswith(("rag/code/", "rag/doc/", "helper/")):
			m = metrics_by_db.get(os.path.basename(full))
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
		d.update(_describe(rel, full, os.path.normcase(os.path.realpath(full)) in configured))
		if getattr(shared.M, "PROJECTS", None):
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
		"missing_projects": _missing_projects(project_id),
		"discovery_pending": getattr(files, "pending", False),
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
		"total_errors": sum(d["error_count"] for d in dbs),	# the listed databases only, like total_queries
		"avg_query_ms": round(sum(shown_ms) / len(shown_ms), 2) if shown_ms else None,
		"p95_query_ms": round(_percentile(shown_ms, 95) or 0.0, 2) if shown_ms else None,
		"max_query_ms": round(max(shown_ms), 2) if shown_ms else None,
		"avg_probe_ms": round(sum(probe_vals) / len(probe_vals), 2) if probe_vals else None,
		"rag_reads": rag_reads,
		"recorded_metric_rows": metric_rows,
		"dbs": dbs,
	}
