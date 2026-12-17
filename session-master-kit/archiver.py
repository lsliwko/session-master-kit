"""State & ledger archiver submodule (lazy-loaded by master.py).

Archives old/closed records out of active state files into timestamped archive files without losing history:
  - inbox:  acked posts in .state/master-inbox.jsonl -> .state/archive/master-inbox-YYYY-MM.jsonl
  - ledger: closed tasks/questions in docs/ledger.jsonl -> docs/archive/ledger-YYYY-MM.jsonl (+ watermark so IDs never collide)
  - stats:  old rows in .state/session-stats.jsonl -> .state/archive/session-stats-YYYY-MM.jsonl (+ monthly rollup row)
  - procs:  archived/done entries in .state/procs.json -> .state/archive/procs-YYYY-MM.jsonl
  - files:  finished agent-status & brief markdown files (excluding keep-list) -> <dir>/archive/YYYY-MM/

Usage:
  python3 -I session-master-kit/master.py archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]
"""
import json, os, re, shutil, sys, time

M = globals().get("M")  # injected by master._submod()

ALL_TARGETS = ("inbox", "ledger", "stats", "procs", "files")


def _parse_ts(val):
	"""Best-effort timestamp/date string -> epoch seconds, or None."""
	if not val:
		return None
	s = str(val).strip()
	if not s:
		return None
	L = M._submod("ledger")
	ep = L._epoch(s)
	if ep is not None:
		return ep
	for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
		try:
			return time.mktime(time.strptime(s[:len(fmt) + 2].rstrip("Z"), fmt))
		except Exception:
			pass
	return None


def _parse_jsonl_bytes(raw):
	"""JSONL bytes -> list of dict rows (bad lines skipped)."""
	sf = M.PC.state_files()
	return [row for _, row, _ in sf.parse_jsonl(raw, sf.is_object) if row is not None]


def _month_of(ts_str, fallback_ep=None):
	"""Return the YYYY-MM of a timestamp string, or of the fallback epoch (now when absent)."""
	m = re.match(r"(\d{4}-\d{2})", str(ts_str or "").strip())
	if m:
		return m.group(1)
	return time.strftime("%Y-%m", time.localtime(fallback_ep or time.time()))


def _append_jsonl_groups(archive_dir, prefix, grouped_rows):
	"""Append rows (bytes = an unchanged line) grouped by YYYY-MM into <archive_dir>/<prefix>-YYYY-MM.jsonl with flush+fsync."""
	os.makedirs(archive_dir, exist_ok=True)
	written = []
	for ym in sorted(grouped_rows):
		rows = grouped_rows[ym]
		if not rows:
			continue
		dest = os.path.join(archive_dir, f"{prefix}-{ym}.jsonl")
		M.PC.state_files().append_jsonl(dest, rows, fsync=True, ensure_ascii=False)
		written.append(dest)
	return written


def _atomic_write_lines(path, rows, raw=()):
	"""JSONL rows -> unique temp file -> fsync -> replace (retried on Windows sharing violations).
	RAW = bytes lines that are not valid rows; they are written unchanged after the rows."""
	M.PC.state_files().rewrite_jsonl(path, list(rows) + list(raw), ensure_ascii=False)


def _archive_inbox(cutoff_ep, dry_run=False):
	"""Move acknowledged inbox posts older than `cutoff_ep` (all of them when None) into monthly archive files.

	Unread posts and answer reminders in their repeat window stay in the inbox. The inbox is rewritten atomically and the read
	cursor is reset to the kept acknowledged posts. Lines that are not valid posts are first copied unchanged to archive/damaged-inbox-lines.jsonl: the rewritten inbox holds only
	their placeholders. Return {"archived", "kept", "files"}; nothing is written when `dry_run` is true.
	"""
	posts, cur = M.read_inbox()
	if not posts or cur <= 0:
		return {"archived": 0, "kept": len(posts), "files": []}
	acked = posts[:cur]
	unread = posts[cur:]
	to_arch, keep_acked = {}, []
	arch_count = 0
	now = time.time()
	for p in acked:
		reminded_at = p.get("answer_reminder_at")
		if isinstance(reminded_at, (int, float)) and now - reminded_at < M.ANSWER_REMINDER_REPEAT_SECONDS:
			keep_acked.append(p)
			continue
		ep = _parse_ts(p.get("ts"))
		if cutoff_ep is None or (ep is not None and ep <= cutoff_ep):
			ym = _month_of(p.get("ts"), ep)
			to_arch.setdefault(ym, []).append(p)
			arch_count += 1
		else:
			keep_acked.append(p)
	if arch_count == 0:
		return {"archived": 0, "kept": len(posts), "files": []}
	files = []
	if not dry_run:
		sf = M.PC.state_files()
		damaged = [raw for _, p, raw in sf.read_jsonl(M.INBOX, sf.is_object) if p is None]
		sf.append_jsonl(os.path.join(M.STATE, "archive", "damaged-inbox-lines.jsonl"), damaged, fsync=True)
		files = _append_jsonl_groups(os.path.join(M.STATE, "archive"), "master-inbox", to_arch)
		kept = keep_acked + unread
		_atomic_write_lines(M.INBOX, kept)
		M.P.write_atomic(M.CURSOR, str(len(keep_acked)))
	return {"archived": arch_count, "kept": len(keep_acked) + len(unread), "files": files}


def _archive_ledger(cutoff_ep, dry_run=False):
	"""10.8.1: read + rewrite under ONE ledger flock, so an event appended by a writer from another state dir (another GUARD, same
	ledger) between the read and the rewrite cannot be dropped."""
	L = M._submod("ledger")
	if dry_run or not hasattr(L, "_with_ledger_lock"):
		return _archive_ledger_locked(cutoff_ep, dry_run)
	return L._with_ledger_lock(lambda: _archive_ledger_locked(cutoff_ep, dry_run))


def _archive_ledger_locked(cutoff_ep, dry_run=False):
	"""Archive the events of closed tasks and questions older than `cutoff_ep` (all closed ones when None); the caller holds the ledger lock.

	Events of an item whose last state is done, answered or superseded go to monthly archive files once its tracked answers are
	handled. The ledger is rewritten with watermark events (highest used T and Q numbers) followed by the kept events, and the task and question views are
	regenerated. Bookmarks and read receipts stay in the active ledger for archive lookup. Return
	{"archived_items", "archived_events", "kept_events", "files"}; nothing is written when `dry_run` is true.
	"""
	L = M._submod("ledger")
	lp = L.ledger_path()
	if not os.path.isfile(lp):
		return {"archived_items": 0, "archived_events": 0, "kept_events": 0, "files": []}
	events = L.ledger_events(False)
	if not events:
		return {"archived_items": 0, "archived_events": 0, "kept_events": 0, "files": []}

	# Determine open vs closed state & closing timestamps for each (kind, id)
	state = {}
	closed_ts = {}
	max_id = {"t": 0, "q": 0}
	for ev in events:
		k = ev.get("kind")
		if ev.get("event") == "watermark" and k in max_id:
			max_id[k] = max(max_id[k], int(ev.get("max_id") or 0))
			continue
		if k not in ("t", "q") or ev.get("id") is None:
			continue
		try:
			nid = int(ev["id"])
		except (TypeError, ValueError):
			continue
		max_id[k] = max(max_id[k], nid)
		e = ev.get("event")
		key = (k, nid)
		if e == "ask":
			state[key] = "conversation"  # author conversations stay available for follow-ups
		elif state.get(key) == "conversation":
			continue
		elif e in ("add", "reopen"):
			state[key] = "open"
			closed_ts.pop(key, None)
		elif e in ("done", "answer", "superseded"):
			state[key] = "closed"
			closed_ts[key] = ev.get("date") or ev.get("ts") or ""

	arch_keys = set()
	pending = {ev["id"] for ev in L.unhandled_answers(events)}
	for key, st in state.items():
		if st != "closed" or (key[0] == "q" and key[1] in pending):
			continue
		ep = _parse_ts(closed_ts.get(key))
		if cutoff_ep is None or (ep is not None and ep <= cutoff_ep):
			arch_keys.add(key)

	if not arch_keys:
		return {"archived_items": 0, "archived_events": 0, "kept_events": len(events), "files": []}

	grouped = {}
	kept = []
	arch_ev_count = 0
	for ev in events:
		if ev.get("event") == "watermark":
			continue
		k = ev.get("kind")
		nid = ev.get("id")
		try:
			key = (k, int(nid)) if (k in ("t", "q") and nid is not None) else None
		except (TypeError, ValueError):
			key = None
		# Keep author metadata available even when the question's conversation is archived.
		if key in arch_keys and not (k == "q" and ev["event"] in ("bookmark", "read")):
			ym = _month_of(closed_ts.get(key) or ev.get("ts"))
			grouped.setdefault(ym, []).append(ev)
			arch_ev_count += 1
		else:
			kept.append(ev)

	# Prepend watermarks so next T<n>/Q<n> IDs never collide with archived items
	watermarks = []
	now_iso = L.ts_now()
	for k in ("q", "t"):
		if max_id[k] > 0:
			watermarks.append({"ts": now_iso, "event": "watermark", "kind": k, "id": max_id[k], "max_id": max_id[k]})
	final_rows = watermarks + kept

	files = []
	if not dry_run:
		def _commit():
			"""Write the archive rows, then replace the ledger with the kept rows and refresh the views (runs under the ledger lock)."""
			arch_dir = os.path.join(os.path.dirname(lp) or M.REPO, "archive")
			written = _append_jsonl_groups(arch_dir, "ledger", grouped)
			_atomic_write_lines(lp, final_rows, L.ledger_damaged_lines())
			M._submod("question_topics").refresh(events, archived=(n for kind, n in arch_keys if kind == "q"))
			L.write_view("t")
			L.write_view("q")
			return written
		files = L._with_ledger_lock(_commit) if hasattr(L, "_with_ledger_lock") else _commit()
	return {
		"archived_items": len(arch_keys),
		"archived_events": arch_ev_count,
		"kept_events": len(final_rows),
		"files": files,
	}


def _archive_stats(cutoff_ep, dry_run=False):
	"""Archive the statistics rows under the lock session-stats.py takes for its rewrite (none for a dry run); see _archive_stats_locked."""
	if dry_run:
		return _archive_stats_locked(cutoff_ep, dry_run)
	with M.PC.state_files().locked(os.path.join(M.STATE, "session-stats.jsonl")):
		return _archive_stats_locked(cutoff_ep)


def _archive_stats_locked(cutoff_ep, dry_run=False):
	"""Move session-stats rows older than `cutoff_ep` (all when None) into monthly archive files, leaving per-month rollup rows.

	The rollups keep the totals per month and provider in the live file, so reports stay complete. Rows appended while the
	file is being processed are preserved. Return {"archived", "kept", "rollups", "files"}; nothing is written when `dry_run` is true.
	"""
	sf = os.path.join(M.STATE, "session-stats.jsonl")
	if not os.path.isfile(sf):
		return {"archived": 0, "kept": 0, "rollups": 0, "files": []}
	try:
		with open(sf, "rb") as f:
			raw = f.read()
	except OSError:
		return {"archived": 0, "kept": 0, "rollups": 0, "files": []}
	size0 = len(raw)	# rows appended by another writer after this read are re-read before the rewrite
	rows = _parse_jsonl_bytes(raw)
	sf_mod = M.PC.state_files()
	damaged = [line for _, row, line in sf_mod.parse_jsonl(raw, sf_mod.is_object) if row is None]	# kept by the rewrite
	if not rows:
		return {"archived": 0, "kept": 0, "rollups": 0, "files": []}

	grouped = {}
	kept = []
	rollups = {}
	arch_count = 0
	for r in rows:
		if r.get("kind") == "archive_rollup":
			kept.append(r)
			continue
		ts_raw = r.get("start") or r.get("time") or ""
		ep = _parse_ts(ts_raw)
		if cutoff_ep is None or (ep is not None and ep <= cutoff_ep):
			ym = _month_of(ts_raw, ep)
			prov = r.get("provider") or M.P.DEFAULT_PROVIDER
			grouped.setdefault(ym, []).append(r)
			arch_count += 1
			rk = (ym, prov, r.get("project_id", "home"))
			ru = rollups.setdefault(rk, {
				"kind": "archive_rollup", "project_id": rk[2],
				"provider": prov,
				"start": f"{ym}-01T00:00",
				"file": f"archive/session-stats-{ym}.jsonl",
				"requests": 0,
				"input": 0,
				"cache_creation": 0,
				"cache_read": 0,
				"output": 0,
				"total_in": 0,
				"fresh": 0,
				"rows_archived": 0,
			})
			for fld in ("requests", "input", "cache_creation", "cache_read", "output", "total_in", "fresh"):
				ru[fld] += int(r.get(fld) or 0)
			ru["rows_archived"] += 1
		else:
			kept.append(r)

	if arch_count == 0:
		return {"archived": 0, "kept": len(rows), "rollups": 0, "files": []}

	final_rows = [rollups[k] for k in sorted(rollups)] + kept
	files = []
	if not dry_run:
		files = _append_jsonl_groups(os.path.join(M.STATE, "archive"), "session-stats", grouped)
		try:
			with open(sf, "rb") as f:
				f.seek(size0)
				for _, row, line in sf_mod.parse_jsonl(f.read(), sf_mod.is_object):
					(damaged if row is None else final_rows).append(line if row is None else row)
		except OSError:
			pass
		_atomic_write_lines(sf, final_rows, damaged)
	return {"archived": arch_count, "kept": len(final_rows), "rollups": len(rollups), "files": files}


def _has_folder(e, copies):
	"""True while the work folder or the project copy of agent entry E exists: the folder clean-up (work_sweep.py) needs the entry."""
	job = e.get("agent")
	if not job:
		return False
	root = M._work_root()
	paths = [e.get("work_dir"), os.path.join(root, job) if root else None]
	paths += [(c or {}).get("path") for n, c in copies.items() if M._job_key(n) == M._job_key(job)]
	return any(p and os.path.lexists(p) for p in paths)


def _archive_procs(cutoff_ep, dry_run=False, closed_statuses=None):
	"""Move finished/archived registry entries older than CUTOFF_EP into monthly archive files; returns counts and written files.

	An agent entry stays while its work folder or project copy exists."""
	procs = M.read_procs()
	if not procs:
		return {"archived": 0, "kept": 0, "files": []}
	grouped = {}
	kept = []
	arch_count = 0
	copies = M._submod("copies").read_registry()
	for e in procs:
		is_finished = bool(e.get("archived") or e.get("done") or e.get("ended"))
		if not is_finished or _has_folder(e, copies):
			kept.append(e)
			continue
		if closed_statuses is not None and e.get("kind") == "agent" and not e.get("archived"):
			path = M._norm_status(e.get("status"))
			if path and path not in closed_statuses and os.path.isfile(path) and not M._looks_finished(path):
				kept.append(e)
				continue
		ts_raw = e.get("ended") or e.get("done") or e.get("archived") or e.get("added") or ""
		ep = _parse_ts(ts_raw)
		if cutoff_ep is None or (ep is not None and ep <= cutoff_ep):
			ym = _month_of(ts_raw, ep)
			grouped.setdefault(ym, []).append(e)
			arch_count += 1
		else:
			kept.append(e)
	if arch_count == 0:
		return {"archived": 0, "kept": len(procs), "files": []}
	files = []
	if not dry_run:
		files = _append_jsonl_groups(os.path.join(M.STATE, "archive"), "procs", grouped)
		M.write_procs(kept)
	return {"archived": arch_count, "kept": len(kept), "files": files}


def _archive_files(cutoff_ep, dry_run=False):
	"""Move finished agent-status & brief markdown files (not in keep_list) into <dir>/archive/YYYY-MM/."""
	tool = M.CONFIG.get("tooling") if isinstance(M.CONFIG.get("tooling"), dict) else {}
	status_dir = os.path.join(M.REPO, tool.get("status_dir") or "docs/agent-status")
	briefs_dir = os.path.join(M.REPO, tool.get("briefs_dir") or "session-master-kit/briefs")
	protected_jobs = {}	# 10.8.1: keep_jobs() is a dict {job: [reasons]}; matched with keep_match (dated and undated job names)
	try:
		if hasattr(M, "keep_jobs"):
			protected_jobs = M.keep_jobs()
	except Exception as ex:
		if not dry_run:	# never move files when the keep-list cannot be computed
			print("archive-state files: keep-list failed (%s): no status/brief file moved" % ex, file=sys.stderr)
			return {"archived": 0, "files": []}

	moved = []
	finished_jobs = {}
	if os.path.isdir(status_dir):
		for fn in sorted(os.listdir(status_dir)):
			if not fn.endswith(".md"):
				continue
			job = fn[:-3]
			if protected_jobs and (job in protected_jobs or M.keep_match(job, protected_jobs)):
				continue
			fp = os.path.join(status_dir, fn)
			if not os.path.isfile(fp):
				continue
			try:
				mtime = os.path.getmtime(fp)
				if cutoff_ep is not None and mtime > cutoff_ep:
					continue
				with open(fp, encoding="utf-8", errors="replace") as f:
					lines = [ln.strip() for ln in f if ln.strip()]
			except OSError:
				continue
			if not lines or not re.match(r"^STATUS:\s*(DONE|FAILED)\b", lines[-1], re.I):
				continue
			ym = time.strftime("%Y-%m", time.localtime(mtime))
			finished_jobs[job] = ym
			dest_dir = os.path.join(status_dir, "archive", ym)
			dest = os.path.join(dest_dir, fn)
			moved.append(dest)
			if not dry_run:
				os.makedirs(dest_dir, exist_ok=True)
				shutil.move(fp, dest)

	if os.path.isdir(briefs_dir) and finished_jobs:
		for job, ym in sorted(finished_jobs.items()):
			bf = os.path.join(briefs_dir, job + ".md")
			if not os.path.isfile(bf):
				continue
			dest_dir = os.path.join(briefs_dir, "archive", ym)
			dest = os.path.join(dest_dir, job + ".md")
			moved.append(dest)
			if not dry_run:
				os.makedirs(dest_dir, exist_ok=True)
				shutil.move(bf, dest)

	return {"archived": len(moved), "files": moved}


def _caller_pid():
	"""Session pid the master check runs for: the session of this process, or the master's when this process is its task loop.

	The task loop is detached, so it has no session among its parents. It counts for the master only while its own pid record
	(pid, start time, fence) names this process and the fence of the lock, and the master process is alive."""
	rec = M._read_state_json(os.path.join(M.STATE, "plugins", "task_progress", "task-loop.pid.json"), dict)
	lock = M.read_lock() or {}
	if (rec.get("pid") == os.getpid() and rec.get("fence_token") and rec["fence_token"] == lock.get("fence_token")
			and M.owner_state({"pid": rec["pid"], "lstart": rec.get("lstart")}) == "alive" and M.owner_state(lock) == "alive"):
		return lock.get("pid")
	return M.session_pid()


def archive_state(older_than_days=30, targets=None, dry_run=False, close_statuses=False, results_now=None):
	"""Run archiving routines under GUARD lock (master-only + fencing-token enforced)."""
	sel = tuple(targets) if targets else ALL_TARGETS
	for t in sel:
		if t not in ALL_TARGETS:
			sys.exit(f"unknown archive target: {t} (valid: {', '.join(ALL_TARGETS)})")
	cutoff_ep = None if older_than_days <= 0 else (time.time() - float(older_than_days) * 86400.0)

	os.makedirs(os.path.dirname(M.GUARD), exist_ok=True)
	with open(M.GUARD, "a+") as g:
		M.lock_ex(g)
		if not dry_run:
			owner = M.master_blocks(_caller_pid(), locked=True)
			if owner:
				sys.exit(f"BLOCKED (master lock): archive-state is master-only. Master is {owner}.")
		results = {}
		if "inbox" in sel:
			results["inbox"] = _archive_inbox(cutoff_ep, dry_run=dry_run)
		if "ledger" in sel:
			results["ledger"] = _archive_ledger(cutoff_ep, dry_run=dry_run)
		if "stats" in sel:
			results["stats"] = _archive_stats(cutoff_ep, dry_run=dry_run)
		if "procs" in sel:
			closed, warnings = M.close_proven_statuses(dry_run) if close_statuses else (None, [])
			results["procs"] = _archive_procs(cutoff_ep, dry_run=dry_run, closed_statuses=closed)
			if close_statuses:
				results["procs"].update(closed_statuses=len(closed), warnings=warnings)
		if "files" in sel:
			results["files"] = _archive_files(cutoff_ep, dry_run=dry_run)
		if results_now is not None:
			results["expired_results"] = M._submod("job_results").prune(results_now, dry_run)
	return results


def cli(raw_args):
	"""Run `master.py archive-state [--older-than DAYS] [--dry-run] [--only ...]`."""
	args = list(raw_args)
	dry_run = "--dry-run" in args
	args = [a for a in args if a != "--dry-run"]
	older_raw = M._opt(args, "--older-than", "30")
	only_raw = M._opt(args, "--only")
	if args:
		sys.exit("usage: master.py archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]")
	try:
		days = float(older_raw)
		if days < 0:
			raise ValueError()
	except ValueError:
		sys.exit("--older-than must be a non-negative number of days")
	targets = [x.strip() for x in only_raw.split(",") if x.strip()] if only_raw else None
	res = archive_state(older_than_days=days, targets=targets, dry_run=dry_run)
	prefix = "[DRY-RUN] " if dry_run else ""
	for k, v in res.items():
		if k == "ledger":
			print(f"{prefix}ledger: archived {v['archived_items']} closed item(s) ({v['archived_events']} events), kept {v['kept_events']} events")
		elif k == "stats":
			print(f"{prefix}stats: archived {v['archived']} row(s) into {v['rollups']} monthly rollup(s), kept {v['kept']} rows")
		elif k == "files":
			print(f"{prefix}files: archived {v['archived']} finished status/brief file(s)")
		else:
			print(f"{prefix}{k}: archived {v['archived']}, kept {v['kept']}")
	return 0
