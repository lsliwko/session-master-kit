"""State & ledger archiver submodule (lazy-loaded by master.py).

Archives old/closed records out of active state files into timestamped archive files without losing history:
  - inbox:  acked posts in .state/master-inbox.jsonl -> .state/archive/master-inbox-YYYY-MM.jsonl
  - ledger: mark closed tasks and questions as archived in a single ledger revision
  - stats:  old rows in .state/session-stats.jsonl -> .state/archive/session-stats-YYYY-MM.jsonl (+ monthly rollup row)
  - procs:  archived/done entries in .state/procs.json -> .state/archive/procs-YYYY-MM.jsonl
  - files:  finished agent-status & brief markdown files (excluding keep-list) -> <dir>/archive/YYYY-MM/

Usage:
  python3 -I session-master-kit/master.py archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]
"""
import contextlib
import json, os, re, shutil, sys, time
from smk.base.binding import for_master
from smk.ledger import access
from smk.base.errors import KitError
from smk.base import once, state_files, timefmt

M = globals().get("M")  # injected by master._submod()

ALL_TARGETS = ("inbox", "ledger", "stats", "procs", "files")


_parse_ts = timefmt.parse_local


def _parse_jsonl_bytes(raw):
	"""JSONL bytes -> list of dict rows (bad lines skipped)."""
	return [row for _, row, _ in state_files.parse_jsonl(raw, state_files.is_object) if row is not None]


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
		from smk.base import local_rows
		for old in state_files.read_rows(dest):
			local_rows.check(old, dest)
		state_files.append_jsonl(dest, rows, fsync=True, ensure_ascii=False)
		written.append(dest)
	return written


@contextlib.contextmanager
def _archived_rows(prefix, grouped, live):
	"""Append the rows GROUPED by month to the archive files PREFIX-YYYY-MM.jsonl -> their paths. When the caller then cannot replace the file
	LIVE, which still holds the rows, the archive files are cut back: the next run would add the same rows again. After the replacement the
	archive holds the only copy and stays, whatever stops the caller."""
	def identity():
		"""Which file LIVE is: a replacement is another one, a row added to it changes nothing. None without a file."""
		try:
			st = os.stat(live)
		except FileNotFoundError:
			return None
		return st.st_dev, st.st_ino

	before = identity()
	folder = os.path.join(M.STATE, "archive")
	paths = [os.path.join(folder, f"{prefix}-{month}.jsonl") for month in grouped]
	sizes = {p: os.path.getsize(p) if os.path.exists(p) else None for p in paths}
	try:
		yield _append_jsonl_groups(folder, prefix, grouped)
	except BaseException:
		if identity() != before:
			raise
		for path, size in sizes.items():
			if size is not None:
				os.truncate(path, size)
			elif os.path.exists(path):
				os.remove(path)
		raise


def _atomic_write_lines(path, rows, raw=()):
	"""JSONL rows -> unique temp file -> fsync -> replace (retried on Windows sharing violations).
	RAW = bytes lines that are not valid rows; they are written unchanged after the rows."""
	state_files.rewrite_jsonl(path, list(rows) + list(raw), ensure_ascii=False)


def _archive_inbox(cutoff_ep, dry_run=False):
	"""Move acknowledged inbox posts older than `cutoff_ep` (all of them when None) into monthly archive files.

	Unread posts and answer reminders in their repeat window stay in the inbox. The inbox is rewritten atomically and the read
	cursor is reset to the kept acknowledged posts. Lines that are not valid posts are first copied unchanged to archive/damaged-inbox-lines.jsonl: the rewritten inbox holds only
	their placeholders. Return {"archived", "kept", "files"}; nothing is written when `dry_run` is true.
	"""
	posts, cur = M.read_inbox(locked=True, dry_run=dry_run)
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
		files = M.archive_posts(to_arch, keep_acked + unread, cur, len(keep_acked))
	return {"archived": arch_count, "kept": len(keep_acked) + len(unread), "files": files}


def _archive_ledger(cutoff_ep, dry_run=False):
	"""10.8.1: read + rewrite under ONE ledger flock, so an event appended by a writer from another state dir (another GUARD, same
	ledger) between the read and the rewrite cannot be dropped."""
	L = access.current(M._submod)
	if dry_run or not hasattr(L, "_with_ledger_lock"):
		return _archive_ledger_locked(cutoff_ep, dry_run)
	# An empty archive must leave the entire state directory unchanged, including diagnostics.
	return L._with_ledger_lock(lambda: _archive_ledger_locked(cutoff_ep, dry_run),
	                           sample_if=lambda result: result["archived_items"] > 0)


def _archive_ledger_locked(cutoff_ep, dry_run=False):
	"""Archive closed items by marking them in one revision under the ledger lock."""
	L = access.current(M._submod)
	from smk.ledger import item_facts
	lp = L.ledger_path()
	if not os.path.isfile(lp):
		return {"archived_items": 0, "archived_events": 0, "kept_events": 0, "files": []}
	events = L.ledger_events(False)
	if not events:
		return {"archived_items": 0, "archived_events": 0, "kept_events": 0, "files": []}

	# Determine open vs closed state & closing timestamps for each (kind, id)
	state = {}
	closed_ts = {}
	staying = set()
	for ev in events:
		k = ev.get("kind")
		if ev.get("event") == "watermark":
			continue
		if k not in ("t", "q") or ev.get("id") is None:
			continue
		try:
			nid = int(ev["id"])
		except (TypeError, ValueError):
			continue
		e = ev.get("event")
		key = (k, nid)
		if e == "ask":
			state[key] = "conversation"  # author conversations stay available for follow-ups
		elif state.get(key) == "conversation":
			continue
		elif e in ("add", "reopen") or e == "answer" and ev.get("stays") or e == "followup" and key in staying:
			state[key] = "open"	# an answered question stays until it is closed
			closed_ts.pop(key, None)
			if e == "answer":
				staying.add(key)
		elif e in ("done", "answer", "superseded") or e == "close" and key in staying:
			state[key] = "closed"
			closed_ts[key] = ev.get("date") or ev.get("ts") or ""

	arch_keys = set()
	pending = {ev["id"] for ev in L.unhandled_answers(events)} | L.continuous_questions(events)	# flagged questions of older ledgers stay
	merged = L.merged_questions(events)
	from smk.ledger import merge
	groups = {merge.root(merged, n) for n in merged}
	waits = {}
	L.ledger_replay("t", events, waits)
	waited = {int(ref[1:]) for refs, _, _ in waits.values() for ref in refs if re.fullmatch(r"Q\d+", ref)}
	threads = L.question_threads(events) if waited else {}
	held = set()
	for n in waited:
		if item_facts.unanswered(threads, n):	# closed without an answer: an open task still waits for it
			while n in threads and n not in held:
				held.add(n)
				n = int(threads[n].get("superseded_by") or 0)	# the question that replaced it decides
	pending |= held
	for key, st in state.items():
		if st != "closed" or (key[0] == "q" and key[1] in pending):
			continue
		ep = _parse_ts(closed_ts.get(key))
		if cutoff_ep is None or (ep is not None and ep <= cutoff_ep):
			arch_keys.add(key)

	for root in groups:
		group = {("q", n) for n in (root, *merge.members(merged, root))}
		if not group <= arch_keys:
			arch_keys.difference_update(group)
	if not arch_keys:
		return {"archived_items": 0, "archived_events": 0, "kept_events": len(events), "files": []}

	arch_ev_count = sum(1 for ev in events if (ev["kind"], ev["id"]) in arch_keys and ev["event"] not in ("bookmark", "read"))
	if not dry_run:
		from smk.ledger import revisions
		L.kit_checkout_guard(lp)
		ts = L.ts_now()
		owners = L.project_ids(events)
		put = {"archive/" + k.upper() + str(n): dict(ts=ts, project_id=owners.get((k, str(n)), "home"))
		       for k, n in sorted(arch_keys)}
		lock = M.read_lock() or {}
		revisions.append(lp, by=lock.get("name") or "master", ts=ts, project=next(iter(put.values()))["project_id"],
		                 op="archive", put=put, kit=M.kit_version(), fence=M.current_fence_token())
		from smk.ledger import question_topics
		for_master(question_topics, M._submod).refresh(events, archived=(n for kind, n in arch_keys if kind == "q"))
		L._write_views(("t", "q"))
		for line in L.copies_lines(compare=True):
			print(line)
	return {"archived_items": len(arch_keys), "archived_events": arch_ev_count,
	        "kept_events": len(events) - arch_ev_count, "files": []}


def _archive_stats(cutoff_ep, dry_run=False):
	"""Archive the statistics rows under the lock session-stats.py takes for its rewrite (none for a dry run); see _archive_stats_locked."""
	if dry_run:
		return _archive_stats_locked(cutoff_ep, dry_run)
	with state_files.locked(os.path.join(M.STATE, "session-stats.jsonl")):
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
	from smk.base import local_rows
	rows = [local_rows.check(row, sf) for row in _parse_jsonl_bytes(raw)]
	damaged = [line for _, row, line in state_files.parse_jsonl(raw, state_files.is_object) if row is None]	# kept by the rewrite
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
				"schema": 1, "kind": "archive_rollup", "project_id": rk[2],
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
		with _archived_rows("session-stats", grouped, sf) as files:
			try:
				with open(sf, "rb") as f:
					f.seek(size0)
					for _, row, line in state_files.parse_jsonl(f.read(), state_files.is_object):
						(damaged if row is None else final_rows).append(line if row is None else row)
			except OSError:
				pass
			_atomic_write_lines(sf, final_rows, damaged)
	return {"archived": arch_count, "kept": len(final_rows), "rollups": len(rollups), "files": files}


def _has_folder(e, copies, by_key=None):
	"""True while the work folder or the project copy of agent entry E exists.
	BY_KEY (job key -> copy paths, built once from COPIES) replaces the scan of every copy per entry."""
	job = e.get("agent")
	if not job:
		return False
	paths = [e.get("work_dir"), *(os.path.join(r, job) for r in M._work_roots())]
	if by_key is None:
		paths += [(c or {}).get("path") for n, c in copies.items() if M._job_key(n) == M._job_key(job)]
	else:
		paths += by_key.get(M._job_key(job), ())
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
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, M._submod).read_registry()
	by_key = {}
	for n, c in copies.items():
		by_key.setdefault(M._job_key(n), []).append((c or {}).get("path"))
	for e in procs:
		is_finished = bool(e.get("archived") or e.get("done") or e.get("ended"))
		if not is_finished or _has_folder(e, copies, by_key):
			kept.append(e)
			continue
		if closed_statuses is not None and e.get("kind") == "agent" and not e.get("archived"):
			path = M._norm_status(e)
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
		with _archived_rows("procs", grouped, os.path.join(M.STATE, "procs.json")) as files:
			M.write_procs(kept)
	return {"archived": arch_count, "kept": len(kept), "files": files}


def _written_at_home(job, key):
	"""True when the home's brief of the name JOB belongs to the job of the added project KEY (written before the project was added): the
	registered jobs of that name or the task in the name say so, and the home has no status file of its own for it."""
	if os.path.isfile(os.path.join(M.status_dir(), job + ".md")):
		return False
	rows = [e for e in M.read_procs() if e.get("kind") == "agent" and job in (e.get("agent"), os.path.basename(e.get("status") or "")[:-3])]
	return {M.entry_key(e) for e in rows or [dict(tasks=M.infer_tasks(job)[0])]} == {key}


def _archive_files(cutoff_ep, dry_run=False):
	"""Move finished agent-status & brief markdown files (not in keep_list) into <dir>/archive/YYYY-MM/ of its own project."""
	protected_jobs = {}	# 10.8.1: keep_jobs() is a dict {job: [reasons]}; matched with keep_match (dated and undated job names)
	try:
		if hasattr(M, "keep_jobs"):
			protected_jobs = M.keep_jobs(strict=True, all_folders=False)
	except Exception as ex:
		if not dry_run:	# never move files when the keep-list cannot be computed
			print("archive-state files: keep-list failed (%s): no status/brief file moved" % ex, file=sys.stderr)
			return {"archived": 0, "files": []}

	moved, finished, skipped = [], {}, set()	# finished: (project, job) -> month

	def skip(folder, ex):
		"""One warning for FOLDER that cannot be read or written; the other folders go on."""
		if folder not in skipped:
			print("archive-state files: %s skipped: %s" % (folder, ex), file=sys.stderr)
		skipped.add(folder)

	def move(path, month):
		"""Move PATH to archive/MONTH beside it. Return whether it is there (in a dry run: would be)."""
		folder, name = os.path.split(path)
		dest = os.path.join(folder, "archive", month, name)
		if os.path.lexists(dest):	# the report of an earlier job of this name
			print("archive-state files: %s stays: %s is there already" % (path, dest), file=sys.stderr)
			return False
		try:
			if not dry_run:
				if not os.access(folder, os.W_OK):	# shutil.move would leave a second copy in the archive
					raise PermissionError("the folder cannot be written")
				os.makedirs(os.path.dirname(dest), exist_ok=True)
				shutil.move(path, dest)
		except OSError as ex:
			skip(folder, ex)
			return False
		moved.append(dest)
		return True

	for key, status_dir in M.status_dirs():
		if not os.path.isdir(status_dir):
			continue
		try:
			names = sorted(os.listdir(status_dir))
		except OSError as ex:
			skip(status_dir, ex)
			continue
		for fn in names:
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
			if move(fp, ym):
				finished[key, job] = ym

	briefs = dict(M.briefs_dirs())
	for (key, job), ym in sorted(finished.items()):
		bf = os.path.join(briefs[key], job + ".md") if key in briefs else ""
		if key != "home" and not os.path.isfile(bf) and _written_at_home(job, key):
			bf = os.path.join(briefs["home"], job + ".md")
		if os.path.isfile(bf):
			move(bf, ym)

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


def _check_master():
	"""Raise unless the caller may archive as master. The caller holds GUARD."""
	owner = M.master_blocks(_caller_pid(), locked=True)
	if owner:
		raise KitError(f"BLOCKED (master lock): archive-state is master-only. Master is {owner}.")


def _due(result):
	"""True when a preview found something to change."""
	if isinstance(result, dict):
		return bool(result.get("archived") or result.get("archived_items") or result.get("closed_statuses"))
	return bool(result)


@once.reads()
def archive_state(older_than_days=30, targets=None, dry_run=False, close_statuses=False, results_now=None):
	"""Run the archiving routines (master-only + fencing-token enforced).

	Each target is first previewed read-only without GUARD. A target with nothing due keeps its preview as the result. Otherwise
	the target runs again under its own GUARD hold (statistics: under their own lock), after the master check, and plans from the files as they are then. A preview
	that fails also falls back to the guarded run, which reports the error or recovers as before."""
	sel = tuple(targets) if targets else ALL_TARGETS
	for t in sel:
		if t not in ALL_TARGETS:
			raise KitError(f"unknown archive target: {t} (valid: {', '.join(ALL_TARGETS)})")
	cutoff_ep = None if older_than_days <= 0 else (time.time() - float(older_than_days) * 86400.0)

	def procs_step(dry):
		"""Close proven reports, then archive finished registry entries."""
		closed, warnings = M.close_proven_statuses(dry) if close_statuses else (None, [])
		res = _archive_procs(cutoff_ep, dry_run=dry, closed_statuses=closed)
		if close_statuses:
			res.update(closed_statuses=len(closed), warnings=warnings)
		return res

	steps = {"inbox": lambda dry: _archive_inbox(cutoff_ep, dry_run=dry), "ledger": lambda dry: _archive_ledger(cutoff_ep, dry_run=dry),
	         "stats": lambda dry: _archive_stats(cutoff_ep, dry_run=dry), "procs": procs_step,
	         "files": lambda dry: _archive_files(cutoff_ep, dry_run=dry)}
	plan = [(t, steps[t]) for t in ALL_TARGETS if t in sel]
	if results_now is not None:
		from smk.agents import job_results
		plan.append(("expired_results", lambda dry: for_master(job_results, M._submod).prune(results_now, dry)))

	from smk.session import locking
	if not dry_run:
		os.makedirs(os.path.dirname(M.GUARD), exist_ok=True)
		with locking.master_guard(M.GUARD, False):
			_check_master()
	results = {}
	for name, step in plan:
		try:
			preview = step(True)
		except Exception:
			preview = None
		if preview is not None and (dry_run or not _due(preview)):
			results[name] = preview
			continue
		with locking.master_guard(M.GUARD, dry_run):
			if not dry_run:
				_check_master()
			if name != "stats":
				results[name] = step(dry_run)
		if name == "stats":	# every writer of the statistics takes their own lock: the long rewrite needs no GUARD
			results[name] = step(dry_run)
	return results


def cli(raw_args):
	"""Run `master.py archive-state [--older-than DAYS] [--dry-run] [--only ...]`."""
	args = list(raw_args)
	dry_run = "--dry-run" in args
	args = [a for a in args if a != "--dry-run"]
	older_raw = M._opt(args, "--older-than", "30")
	only_raw = M._opt(args, "--only")
	if args:
		raise KitError("usage: master.py archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]")
	try:
		days = float(older_raw)
		if days < 0:
			raise ValueError()
	except ValueError:
		raise KitError("--older-than must be a non-negative number of days")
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
