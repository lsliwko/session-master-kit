"""Task progress bar, status lifecycle, and ETA estimation plugin for session-master-kit.

Features:
- Register tasks with initial time estimates:
    python3 -I session-master-kit/master.py t-reg --title "Title" --est 2h [--state idle|in_progress] [--category code] "Task text"
- Update estimate, remaining time, progress %, and status (master OR sub-agents):
    python3 -I session-master-kit/master.py t-est N [--est 1h30m | --remaining 25m] [--pct 60] [--state in_progress|idle|blocked|review|done|failed] [--by NAME] [--note "..."]
- Inspect progress bars & ETAs in CLI or JSON:
    python3 -I session-master-kit/master.py t-progress [--all] [--json] [--history N]
- Auto-hooks: t_add (initializes idle row + parses inline [est: ...]), t_done (marks done 100%),
  agent_add (auto-starts idle linked tasks -> in_progress), agent_done / lazy reconcile (agent finished -> its in_progress task back to idle), brief_pitfalls (instructs sub-agents on t-est).
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

version = "1.0.0"

CANONICAL_STATES = ("idle", "in_progress", "blocked", "review", "done", "failed")
ACTIVE_STATES = frozenset(("in_progress", "review"))
TERMINAL_STATES = frozenset(("done", "failed"))

IMPORTANCE_RANKS = {
	"critical": 4,
	"high": 3,
	"medium": 2,
	"low": 1,
}
IMPORTANCE_ALIASES = {
	"critical": "critical",
	"crit": "critical",
	"urgent": "critical",
	"blocker": "critical",
	"p0": "critical",
	"4": "critical",
	"high": "high",
	"hi": "high",
	"p1": "high",
	"3": "high",
	"medium": "medium",
	"med": "medium",
	"normal": "medium",
	"p2": "medium",
	"2": "medium",
	"low": "low",
	"lo": "low",
	"minor": "low",
	"p3": "low",
	"1": "low",
}

STATE_ALIASES = {
	"idle": "idle",
	"open": "idle",
	"queued": "idle",
	"pending": "idle",
	"todo": "idle",
	"in_progress": "in_progress",
	"in-progress": "in_progress",
	"inprogress": "in_progress",
	"doing": "in_progress",
	"active": "in_progress",
	"working": "in_progress",
	"running": "in_progress",
	"started": "in_progress",
	"blocked": "blocked",
	"paused": "blocked",
	"waiting": "blocked",
	"hold": "blocked",
	"on_hold": "blocked",
	"on-hold": "blocked",
	"review": "review",
	"verifying": "review",
	"testing": "review",
	"qa": "review",
	"done": "done",
	"completed": "done",
	"complete": "done",
	"finished": "done",
	"closed": "done",
	"failed": "failed",
	"error": "failed",
	"cancelled": "failed",
	"canceled": "failed",
	"aborted": "failed",
}

_DUR_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(days|day|d|hours|hour|hrs|hr|h|minutes|minute|mins|min|m|seconds|second|secs|sec|s)(?![a-zA-Z])", re.IGNORECASE)
_INLINE_EST_RE = re.compile(r"(?:\[\s*est\s*[:=]\s*([^\]]+)\]|(?<!\w)est\s*[:=]\s*([0-9][0-9a-zA-Z.]*))", re.IGNORECASE)
_INLINE_IMP_RE = re.compile(r"(?:\[\s*(?:imp|importance|priority)\s*[:=]\s*([^\]]+)\]|(?<!\w)(?:imp|importance|priority)\s*[:=]\s*([a-zA-Z0-9]+))", re.IGNORECASE)
_ADDED_TASK_RE = re.compile(r"\badded T(\d+):", re.IGNORECASE)


def normalize_importance(raw):
	if raw is None:
		return None
	key = str(raw).strip().lower()
	if key in IMPORTANCE_ALIASES:
		return IMPORTANCE_ALIASES[key]
	raise ValueError(f"unknown importance '{raw}' (expected one of: critical, high, medium, low, or P0..P3)")


def importance_rank(imp):
	return IMPORTANCE_RANKS.get((imp or "medium").lower(), 2)


def normalize_state(raw):
	if raw is None:
		return None
	key = str(raw).strip().lower().replace(" ", "_")
	if key in STATE_ALIASES:
		return STATE_ALIASES[key]
	raise ValueError(f"unknown state '{raw}' (expected one of: {', '.join(CANONICAL_STATES)})")


def parse_duration(raw):
	"""Parse human duration ('30m', '1.5h', '2h30m', '45s', '1d', or bare minutes '45') into integer seconds."""
	if raw is None:
		return None
	s = str(raw).strip()
	if not s:
		return None
	if re.fullmatch(r"\d+(?:\.\d+)?", s):
		val = float(s)
		if val < 0:
			raise ValueError(f"duration must be >= 0: {raw}")
		return int(round(val * 60))

	total = 0.0
	pos = 0
	for m in _DUR_TOKEN_RE.finditer(s):
		gap = s[pos:m.start()].strip()
		if gap:
			raise ValueError(f"cannot parse duration '{raw}' (unexpected '{gap}')")
		val = float(m.group(1))
		unit = m.group(2).lower()
		if unit.startswith("d"):
			total += val * 86400.0
		elif unit.startswith("h"):
			total += val * 3600.0
		elif unit.startswith("m"):
			total += val * 60.0
		elif unit.startswith("s"):
			total += val
		pos = m.end()
	tail = s[pos:].strip()
	if pos == 0 or tail:
		raise ValueError(f"cannot parse duration '{raw}' (examples: 30m, 1h30m, 2h, 45s, 1d)")
	return int(round(total))


def format_duration(seconds):
	if seconds is None:
		return "—"
	neg = seconds < 0
	s = int(round(abs(seconds)))
	if s < 60:
		txt = f"{s}s"
	else:
		days, rem = divmod(s, 86400)
		hours, rem = divmod(rem, 3600)
		mins, _ = divmod(rem, 60)
		parts = []
		if days:
			parts.append(f"{days}d")
		if hours:
			parts.append(f"{hours}h")
		if mins or not parts:
			parts.append(f"{mins}m")
		txt = " ".join(parts[:2])
	return f"-{txt}" if neg else txt


def ascii_bar(pct, width=12):
	p = max(0, min(100, int(round(pct))))
	filled = int(round(p * width / 100.0))
	return "[" + ("#" * filled) + ("-" * (width - filled)) + "]"


def _init_db(conn):
	conn.execute(
		"""
		CREATE TABLE IF NOT EXISTS task_progress (
			task_id INTEGER PRIMARY KEY,
			state TEXT NOT NULL DEFAULT 'idle',
			importance TEXT NOT NULL DEFAULT 'medium',
			progress_pct INTEGER,
			progress_is_explicit INTEGER NOT NULL DEFAULT 0,
			est_seconds INTEGER,
			initial_est_seconds INTEGER,
			accumulated_seconds REAL NOT NULL DEFAULT 0.0,
			started_at REAL,
			completed_at REAL,
			eta_epoch REAL,
			updated_at REAL NOT NULL,
			updated_by TEXT NOT NULL DEFAULT 'master',
			note TEXT NOT NULL DEFAULT ''
		)
		"""
	)
	conn.execute(
		"""
		CREATE TABLE IF NOT EXISTS task_progress_history (
			id INTEGER PRIMARY KEY AUTOINCREMENT,
			task_id INTEGER NOT NULL,
			ts REAL NOT NULL,
			actor TEXT NOT NULL,
			state TEXT NOT NULL,
			importance TEXT,
			progress_pct INTEGER,
			progress_is_explicit INTEGER NOT NULL DEFAULT 0,
			est_seconds INTEGER,
			remaining_seconds INTEGER,
			note TEXT NOT NULL DEFAULT ''
		)
		"""
	)
	# Idempotent schema upgrade for existing DBs created before importance/progress provenance columns
	tp_cols = {r[1] for r in conn.execute("PRAGMA table_info(task_progress)").fetchall()}
	if "importance" not in tp_cols:
		conn.execute("ALTER TABLE task_progress ADD COLUMN importance TEXT NOT NULL DEFAULT 'medium'")
	if "progress_is_explicit" not in tp_cols:
		conn.execute("ALTER TABLE task_progress ADD COLUMN progress_is_explicit INTEGER NOT NULL DEFAULT 0")
		# Positive legacy percentages were agent reports; zero was also the old default and is ambiguous.
		conn.execute("UPDATE task_progress SET progress_is_explicit = CASE WHEN progress_pct > 0 THEN 1 ELSE 0 END")
	tph_cols = {r[1] for r in conn.execute("PRAGMA table_info(task_progress_history)").fetchall()}
	if "importance" not in tph_cols:
		conn.execute("ALTER TABLE task_progress_history ADD COLUMN importance TEXT")
	if "progress_is_explicit" not in tph_cols:
		conn.execute("ALTER TABLE task_progress_history ADD COLUMN progress_is_explicit INTEGER NOT NULL DEFAULT 0")
		conn.execute("UPDATE task_progress_history SET progress_is_explicit = CASE WHEN progress_pct > 0 THEN 1 ELSE 0 END")
	conn.execute("CREATE INDEX IF NOT EXISTS idx_tph_task ON task_progress_history(task_id, ts)")


def _row_to_dict(cur, row):
	if row is None:
		return None
	cols = [d[0] for d in cur.description]
	return dict(zip(cols, row))


def _get_row(conn, task_id):
	cur = conn.execute("SELECT * FROM task_progress WHERE task_id = ?", (int(task_id),))
	return _row_to_dict(cur, cur.fetchone())


def _all_rows(conn):
	cur = conn.execute("SELECT * FROM task_progress ORDER BY task_id ASC")
	cols = [d[0] for d in cur.description]
	return [dict(zip(cols, r)) for r in cur.fetchall()]


def compute_view(row, now=None):
	"""Compute live elapsed, remaining, ETA, overdue, and effective progress % from a stored task_progress row."""
	now = time.time() if now is None else float(now)
	state = row.get("state") or "idle"
	est = row.get("est_seconds")
	init_est = row.get("initial_est_seconds")
	acc = float(row.get("accumulated_seconds") or 0.0)
	started_at = row.get("started_at")
	stored_pct = row.get("progress_pct")
	explicit_flag = row.get("progress_is_explicit")
	if explicit_flag is None:
		# Dashboard reads may see a legacy DB before its first writer runs the migration.
		explicit_flag = stored_pct is not None and int(stored_pct) > 0
	explicit_pct = stored_pct if explicit_flag else None

	elapsed = acc + (max(0.0, now - float(started_at)) if started_at is not None and state in ACTIVE_STATES else 0.0)
	has_elapsed_basis = (started_at is not None and state in ACTIVE_STATES) or acc > 0
	elapsed_i = int(round(elapsed))

	remaining_i = None
	eta_epoch = None
	overdue = False

	if state == "done":
		pct = 100
		pct_source = "done"
		remaining_i = 0
		eta_epoch = row.get("completed_at") or row.get("updated_at")
	elif state == "failed":
		pct = int(explicit_pct) if explicit_pct is not None else (
			min(99, int(round(elapsed * 100.0 / est))) if (est and est > 0 and has_elapsed_basis) else 0
		)
		pct_source = "explicit" if explicit_pct is not None else ("time" if (est and est > 0 and has_elapsed_basis) else "none")
		remaining_i = None
	elif state == "idle" and not has_elapsed_basis:
		pct = int(explicit_pct) if explicit_pct is not None else 0
		pct_source = "explicit" if explicit_pct is not None else "idle"
		remaining_i = int(est) if est is not None else None
	else:
		# Active or paused with elapsed time.
		if est is not None and est > 0:
			remaining_f = float(est) - elapsed
			remaining_i = int(round(remaining_f))
			if remaining_f < 0:
				overdue = True
			if state in ACTIVE_STATES:
				eta_epoch = now + remaining_f
		if explicit_pct is not None:
			pct = max(0, min(100, int(explicit_pct)))
			pct_source = "explicit"
		elif est is not None and est > 0 and has_elapsed_basis:
			pct = max(0, min(99, int(round(elapsed * 100.0 / est))))
			pct_source = "time"
		else:
			pct = 0
			pct_source = "none"

	if eta_epoch is not None:
		eta_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(eta_epoch))
		eta_hm = time.strftime("%H:%M", time.localtime(eta_epoch))
		if time.strftime("%Y-%m-%d", time.localtime(eta_epoch)) != time.strftime("%Y-%m-%d", time.localtime(now)):
			eta_display = time.strftime("%m-%d %H:%M", time.localtime(eta_epoch))
		else:
			eta_display = eta_hm
	else:
		eta_iso = None
		eta_display = "not started" if state == "idle" and not has_elapsed_basis else ("paused" if state in ("idle", "blocked") else "—")

	imp = row.get("importance") or "medium"
	return {
		"task_id": int(row["task_id"]),
		"state": state,
		"importance": imp,
		"importance_rank": importance_rank(imp),
		"progress_pct": pct,
		"progress_source": pct_source,
		"est_seconds": est,
		"initial_est_seconds": init_est,
		"elapsed_seconds": elapsed_i,
		"remaining_seconds": remaining_i,
		"eta_epoch": eta_epoch,
		"eta_iso": eta_iso,
		"eta_display": eta_display,
		"overdue": overdue,
		"updated_at": row.get("updated_at"),
		"updated_by": row.get("updated_by") or "master",
		"progress_is_explicit": bool(explicit_flag),
		"note": row.get("note") or "",
	}


def upsert_task_progress(
	conn,
	task_id,
	*,
	state=None,
	importance=None,
	est_seconds=None,
	remaining_seconds=None,
	progress_pct=None,
	actor="master",
	note=None,
	is_registration=False,
	reopened=False,
	now=None,
):
	now = time.time() if now is None else float(now)
	tid = int(task_id)
	cur_row = _get_row(conn, tid)

	prev_state = cur_row["state"] if cur_row else "idle"
	new_state = normalize_state(state) if state is not None else prev_state
	prev_imp = (cur_row.get("importance") or "medium") if cur_row else "medium"
	new_imp = normalize_importance(importance) if importance is not None else prev_imp

	acc = float(cur_row["accumulated_seconds"]) if cur_row else 0.0
	started_at = cur_row["started_at"] if cur_row else None
	completed_at = cur_row["completed_at"] if cur_row else None
	progress_is_explicit = bool(cur_row.get("progress_is_explicit")) if cur_row else False
	if progress_pct is not None:
		progress_is_explicit = True

	# Account for elapsed time up to `now` when active
	if prev_state in ACTIVE_STATES and started_at is not None:
		acc += max(0.0, now - float(started_at))
		started_at = now

	if new_state in ACTIVE_STATES:
		if started_at is None:
			started_at = now
		completed_at = None
	elif new_state in TERMINAL_STATES:
		started_at = None
		completed_at = now
	else:
		# idle or blocked: pause clock
		started_at = None
		completed_at = None

	prev_est = cur_row["est_seconds"] if cur_row else None
	prev_init_est = cur_row["initial_est_seconds"] if cur_row else None

	if remaining_seconds is not None:
		new_est = int(round(acc + float(remaining_seconds)))
	elif est_seconds is not None:
		new_est = int(est_seconds)
	else:
		new_est = prev_est

	if is_registration or prev_init_est is None:
		new_init_est = new_est if new_est is not None else prev_init_est
	else:
		new_init_est = prev_init_est

	# A fresh attempt keeps the estimate and history but starts a new clock.
	if reopened:
		acc = 0.0
		progress_is_explicit = False
		new_pct = 0
	elif new_state == "done":
		new_pct = 100
	elif progress_pct is not None:
		new_pct = max(0, min(100, int(progress_pct)))
	elif cur_row is not None:
		new_pct = cur_row["progress_pct"]
	else:
		new_pct = 0 if new_state == "idle" else None

	new_note = note if note is not None else (cur_row["note"] if cur_row else "")

	eta_epoch = None
	rem_for_hist = remaining_seconds
	if new_state in ACTIVE_STATES and new_est is not None:
		rem_calc = float(new_est) - acc
		eta_epoch = now + rem_calc
		if rem_for_hist is None:
			rem_for_hist = int(round(rem_calc))
	elif new_state == "done":
		eta_epoch = completed_at
		rem_for_hist = 0
	elif new_est is not None and rem_for_hist is None:
		rem_for_hist = max(0, int(round(float(new_est) - acc)))

	conn.execute("BEGIN IMMEDIATE")
	try:
		conn.execute(
			"""
			INSERT INTO task_progress
				(task_id, state, importance, progress_pct, progress_is_explicit, est_seconds, initial_est_seconds,
				 accumulated_seconds, started_at, completed_at, eta_epoch, updated_at, updated_by, note)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
			ON CONFLICT(task_id) DO UPDATE SET
				state = excluded.state,
				importance = excluded.importance,
				progress_pct = excluded.progress_pct,
				progress_is_explicit = excluded.progress_is_explicit,
				est_seconds = excluded.est_seconds,
				initial_est_seconds = excluded.initial_est_seconds,
				accumulated_seconds = excluded.accumulated_seconds,
				started_at = excluded.started_at,
				completed_at = excluded.completed_at,
				eta_epoch = excluded.eta_epoch,
				updated_at = excluded.updated_at,
				updated_by = excluded.updated_by,
				note = excluded.note
			""",
			(
				tid, new_state, new_imp, new_pct, int(progress_is_explicit), new_est, new_init_est,
				acc, started_at, completed_at, eta_epoch, now, str(actor or "master"), str(new_note or ""),
			),
		)
		conn.execute(
			"""
			INSERT INTO task_progress_history
				(task_id, ts, actor, state, importance, progress_pct, progress_is_explicit, est_seconds, remaining_seconds, note)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
			""",
			(tid, now, str(actor or "master"), new_state, new_imp, new_pct, int(progress_is_explicit), new_est, rem_for_hist, str(new_note or "")),
		)
		conn.execute("COMMIT")
	except Exception:
		conn.execute("ROLLBACK")
		raise

	return compute_view(_get_row(conn, tid), now=now)


def _status_final_line(project_dir, path):
	"""The `STATUS: DONE|FAILED|PARTIAL` line when it is the last non-empty line of an agent status file, else None."""
	if not path:
		return None
	p = path if os.path.isabs(path) else os.path.join(project_dir, path)
	try:
		with open(p, "rb") as f:
			f.seek(0, 2)
			f.seek(max(0, f.tell() - 16384))
			lines = [l.strip() for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
	except Exception:
		return None
	return lines[-1] if lines and re.match(r"^STATUS: (DONE|FAILED|PARTIAL)\b", lines[-1]) else None


def reconcile_owners(conn, procs_path, project_dir, titles=None, now=None):
	"""T83: an in_progress task whose owner (updated_by) is a registered agent that is no longer running, with no other running linked
	agent, goes back to idle ("AGENT finished (STATUS ...); task still open"). Never touches done tasks or master/user-set rows."""
	rows = [r for r in _all_rows(conn) if r.get("state") == "in_progress"]
	if not rows:
		return []
	try:
		with open(procs_path) as f:
			agents = [e for e in json.load(f) if e.get("kind") == "agent"]
	except Exception:
		return []
	def final(e):
		return e.get("final") or _status_final_line(project_dir, e.get("status"))
	def running(e):
		return not (e.get("done") or e.get("ended") or e.get("archived") or final(e))
	changed = []
	for r in rows:
		tid, owner = r["task_id"], str(r.get("updated_by") or "")
		meta = (titles or {}).get(tid)
		if meta is not None and not meta["open"]:
			continue
		own = [e for e in agents if owner and owner in (e.get("agent"), e.get("agent_id"))]
		if not own or any(running(e) for e in own):
			continue
		if any(running(e) and tid in (e.get("tasks") or []) for e in agents):
			continue
		fin = next((final(e) for e in reversed(own) if final(e)), None) or "STATUS: DONE (agent-done)"
		upsert_task_progress(conn, tid, state="idle", actor=owner, note=f"{owner} finished ({fin}); task still open", now=now)
		changed.append(tid)
	return changed


def _pop_opt(args, flag, default=None):
	if flag in args:
		i = args.index(flag)
		if i + 1 >= len(args):
			raise ValueError(f"missing value after {flag}")
		val = args[i + 1]
		del args[i:i + 2]
		return val
	return default


def _parse_task_id(raw):
	s = str(raw).strip().upper()
	if s.startswith("T"):
		s = s[1:]
	if not s.isdigit():
		raise ValueError(f"invalid task id '{raw}' (expected integer or T<n>)")
	return int(s)


def _load_ledger_titles(project_dir):
	"""Read task titles and open/done status from docs/open-tasks.md (read-only)."""
	tasks_md = os.path.join(project_dir, "docs", "open-tasks.md")
	out = {}
	if not os.path.exists(tasks_md):
		return out
	section = "open"
	cur_id = None
	with open(tasks_md, encoding="utf-8") as f:
		for line in f:
			# Indented lines belong to the task description, even if they look like headings.
			s = line.rstrip()
			if s.startswith("## Done"):
				section = "done"
				cur_id = None
				continue
			if s.startswith("## Open"):
				section = "open"
				cur_id = None
				continue
			m = re.match(r"^### T(\d+)\s*\|\s*(.+)$", s)
			if m:
				cur_id = int(m.group(1))
				out[cur_id] = {"title": m.group(2).strip(), "open": section == "open", "ledger_status": ""}
			elif cur_id is not None and s.startswith("- Status:"):
				out[cur_id]["ledger_status"] = s[len("- Status:"):].strip()
	return out


def _format_task_line(view, title=""):
	tid = view["task_id"]
	st = view["state"].upper()
	imp = (view.get("importance") or "medium").upper()
	bar = ascii_bar(view["progress_pct"])
	est_str = format_duration(view["est_seconds"])
	if view["initial_est_seconds"] is not None and view["est_seconds"] is not None and view["initial_est_seconds"] != view["est_seconds"]:
		est_str += f" (was {format_duration(view['initial_est_seconds'])})"
	elapsed_str = format_duration(view["elapsed_seconds"])
	if view["state"] == "done":
		time_part = f"est {est_str} | actual {elapsed_str}"
	elif view["state"] == "idle":
		time_part = f"est {est_str} | not started"
	elif view["overdue"]:
		time_part = f"est {est_str} | elapsed {elapsed_str} | OVERDUE +{format_duration(abs(view['remaining_seconds']))}"
	else:
		rem_str = format_duration(view["remaining_seconds"]) if view["remaining_seconds"] is not None else "—"
		time_part = f"est {est_str} | elapsed {elapsed_str} | rem {rem_str} | ETA {view['eta_display']}"
	by_part = f" | by {view['updated_by']}" if view.get("updated_by") else ""
	note_part = f" — {view['note']}" if view.get("note") else ""
	title_part = f" {title}" if title else ""
	return f"T{tid} [{imp:8s}] [{st:11s}] {bar} {view['progress_pct']:3d}% | {time_part}{by_part}{title_part}{note_part}"


def _loop_owner(master):
	# live_lock() can elect a replacement. This command must only observe.
	lock = master.read_lock()
	if not lock or not lock.get("lstart") or not lock.get("fence_token") or not lock.get("provider"):
		return None
	if master.owner_state(lock) != "alive" or master._owner_mismatch(lock, master.session_pid()):
		return None
	return lock


def _loop_quota(state, provider, config, settings, now):
	"""Only accept fresh local snapshots. Never start a provider CLI or probe."""
	path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "provider_quota.py")
	spec = importlib.util.spec_from_file_location("task_loop_quota", path)
	pq = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(pq)
	threshold = pq.resolve_thresholds(config, settings)["block_below_pct"]
	cache = {"gpt": ("codex-rate-limits-cache.json", "codex", 60),
	         "gemini": ("agy-usage-cache.json", "agy", 120)}.get(provider)
	try:
		if cache and os.path.isfile(os.path.join(state, cache[0])):
			filename, key, default = cache
			with open(os.path.join(state, filename), encoding="utf-8") as f:
				data = json.load(f)
			ttl = (config.get("provider_quotas") or {}).get(key + "_cache_ttl_seconds", default)
			if data.get("error") or not 0 <= now - data["fetched_at"] < min(float(ttl), 300):
				return False
			epochs = data.get("reset_epochs", [])
			if provider == "gemini":
				# Gemini can include resets already reflected in this snapshot.
				if not isinstance(epochs, list) or any(
					type(epoch) not in (int, float) or not 0 < epoch < float("inf")
					or data["fetched_at"] < epoch <= now for epoch in epochs
				):
					return False
			elif any(epoch <= now for epoch in epochs):
				return False
			pct = data["probe"]["remaining_pct"]
		else:
			data = pq.load_quota_overrides(state).get(provider, {})
			if not 0 <= now - data["updated_epoch"] < 300 or (data.get("resets_epoch") and data["resets_epoch"] <= now):
				return False
			pct = data["remaining_pct"]
		return type(pct) in (int, float) and threshold < pct <= 100
	except (OSError, ValueError, TypeError, KeyError, AttributeError):
		return False


def _loop_tasks(titles, rows, now):
	progress = {row["task_id"]: row for row in rows}
	pending, stalled = [], []
	for tid, meta in titles.items():
		status = meta["ledger_status"].lower()
		if not meta["open"] or status.startswith(("blocked", "waiting", "hold", "paused")):
			continue
		row = progress.get(tid, {})
		state = row.get("state", "idle")
		if state == "idle" and status.startswith(("idle", "open")):
			pending.append((-importance_rank(row.get("importance")), tid))
		elif state in ACTIVE_STATES and now - row["updated_at"] >= 300:
			stalled.append(tid)
	return {"pending": [tid for _, tid in sorted(pending)], "stalled": sorted(stalled)}


def _pause_state(path, owner):
	"""True = paused for this master session, False = not paused, None = unreadable or foreign pause file."""
	try:
		saved = json.loads(Path(path).read_text(encoding="utf-8"))
	except FileNotFoundError:
		return False
	except (OSError, ValueError):
		return None
	session = {key: owner[key] for key in ("pid", "lstart", "fence_token")}
	if not isinstance(saved, dict) or saved.keys() != session.keys():
		return None
	return saved == session


def _loop_lines(tasks):
	"""T60: the push texts for the master (pending work first, then stalled tasks)."""
	lines = []
	if tasks["pending"]:
		first = tasks["pending"][0]
		lines.append("task loop: %d pending tasks: start T%d now (do not wait for the user)%s" % (
			len(tasks["pending"]), first, "; then " + ", ".join("T%d" % t for t in tasks["pending"][1:4]) if len(tasks["pending"]) > 1 else ""))
	for tid in tasks["stalled"]:
		lines.append("task loop: task T%d stalled >5 min: check with sub-agent (master.py t-progress, status file)" % tid)
	return lines


def _loop_snapshot(api, master, owner, now=None):
	"""-> (skip reason or None, lines). Observes only: pause file, provider settings, local task state and local quota snapshots."""
	import sqlite3
	from contextlib import closing
	from pathlib import Path
	now = time.time() if now is None else now
	paused = _pause_state(api.state_path("task-loop-pause.json"), owner)
	if paused is None:
		return "invalid pause state", []
	if paused:
		return "paused", []
	settings = master.P.saved_settings(api.state_dir, master.CONFIG)
	if not master.P.context_limits(owner["provider"], master.CONFIG, settings)["task_loop_enabled"]:
		return "task loop disabled", []
	path = api.state_path("task_progress.db")
	rows = []
	if os.path.isfile(path):
		with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
			rows = _all_rows(conn)
	tasks = _loop_tasks(_load_ledger_titles(getattr(api, "project_dir", None) or os.getcwd()), rows, now)
	if not _loop_quota(api.state_dir, owner["provider"], master.CONFIG, settings, now):
		return "quota low or unconfirmed", []
	lines = _loop_lines(tasks)
	try:
		lines = list(lines) + master.watchdog_lines()	# T80: stalled sub-agents (once per state)
	except Exception:
		pass
	return None, lines


def register(api):
	"""Register the task-progress commands and hooks with the master plugin API."""
	project_dir =getattr(api, "project_dir", None) or os.getcwd()
	kit_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	master_py = os.path.join(kit_dir, "master.py")

	def _db():
		conn = api.sqlite("task_progress.db")
		_init_db(conn)
		try:	# T83: lazily revert tasks still "in_progress" for an agent that has finished
			reconcile_owners(conn, os.path.join(api.state_dir, "procs.json"), project_dir)
		except Exception:
			pass
		return conn

	def cmd_loop_check(args):
		import sqlite3
		from contextlib import closing
		from pathlib import Path

		if args and args not in (["--pause"], ["--resume"]):
			print("usage: master.py task-loop-check [--pause | --resume]", file=sys.stderr)
			return 0 if args in (["-h"], ["--help"]) else 2
		master = sys.modules["__main__"]
		owner = _loop_owner(master)
		if not owner:
			print("skipped: unverified master")
			return 1
		pause = Path(api.state_path("task-loop-pause.json"))
		session = {key: owner[key] for key in ("pid", "lstart", "fence_token")}

		def paused():
			try:
				saved = json.loads(pause.read_text(encoding="utf-8"))
			except FileNotFoundError:
				return False
			except ValueError:
				return None
			if not isinstance(saved, dict) or saved.keys() != session.keys():
				return None
			return saved == session

		def invalid_pause():
			print("skipped: invalid pause state. Run --pause then --resume to repair.")
			return 1

		if args:
			# Serialize changes with claim() so stale callers cannot overwrite a successor's pause.
			with open(master.GUARD, "a+") as guard:
				master.lock_ex(guard)
				if _loop_owner(master) != owner:
					print("skipped: master changed")
					return 1
				if args == ["--pause"]:
					tmp = pause.with_suffix(".tmp")
					tmp.write_text(json.dumps(session), encoding="utf-8")
					tmp.replace(pause)
					print("task checks paused for this session")
					return 0
				status = paused()
				if status is None:
					return invalid_pause()
				if status:
					pause.unlink()
				print("session pause cleared. Provider settings still apply.")
				return 0
		status = paused()
		if status is None:
			return invalid_pause()
		if status:
			print("skipped: task checks paused")
			return 0
		provider = owner["provider"]
		settings = master.P.saved_settings(api.state_dir, master.CONFIG)
		if not master.P.context_limits(provider, master.CONFIG, settings)["task_loop_enabled"]:
			print("skipped: task loop disabled")
			return 0
		path = Path(api.state_path("task_progress.db"))
		rows = []
		if path.is_file():
			with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
				rows = _all_rows(conn)
		now = time.time()
		tasks = _loop_tasks(_load_ledger_titles(project_dir), rows, now)
		if not _loop_quota(api.state_dir, provider, master.CONFIG, settings, now):
			print("skipped: quota low or unconfirmed")
			return 0
		with open(master.GUARD, "a+") as guard:
			master.lock_ex(guard)
			if _loop_owner(master) != owner:
				print("skipped: master changed")
				return 1
			status = paused()
			if status is None:
				return invalid_pause()
			print("skipped: task checks paused" if status else json.dumps(tasks))
		return 0

	def _main():
		return sys.modules["__main__"]

	def _notify_ok(text, gap):
		"""Do not repeat the same push text within GAP seconds (state file)."""
		path = api.state_path("task-loop-notified.json")
		try:
			seen = json.loads(Path(path).read_text(encoding="utf-8"))
		except (OSError, ValueError):
			seen = {}
		if not isinstance(seen, dict):
			seen = {}
		now = time.time()
		if now - float(seen.get(text) or 0) < gap:
			return False
		seen = {k: v for k, v in seen.items() if isinstance(v, (int, float)) and now - v < 3600}
		seen[text] = now
		tmp = path + ".tmp.%d" % os.getpid()
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump(seen, f)
		os.replace(tmp, path)
		return True

	def _post_master(text):
		"""Append to the master inbox (observe-only: no election, unlike master.post)."""
		M = _main()
		entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "task-loop", "pid": os.getpid(), "text": text}
		fence = M.current_fence_token()
		if fence > 0:
			entry["fence"] = fence
		os.makedirs(os.path.dirname(M.INBOX), exist_ok=True)
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			with open(M.INBOX, "a", encoding="utf-8") as f:
				f.write(json.dumps(entry, ensure_ascii=False) + "\n")

	def _pid_file():
		return api.state_path("task-loop.pid.json")

	def _loop_running():
		try:
			rec = json.loads(Path(_pid_file()).read_text(encoding="utf-8"))
			return rec if _main().owner_state({"pid": rec["pid"], "lstart": rec.get("lstart")}) == "alive" else None
		except (OSError, ValueError, KeyError, TypeError):
			return None

	def _spawn_loop():
		kwargs = _main().detach_kwargs() if hasattr(_main(), "detach_kwargs") else {}
		subprocess.Popen([sys.executable, "-I", master_py, "task-loop", "run"], cwd=project_dir, stdin=subprocess.DEVNULL,
		                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)

	def _write_pause(owner):
		tmp = api.state_path("task-loop-pause.json") + ".tmp"
		with open(tmp, "w", encoding="utf-8") as f:
			json.dump({key: owner[key] for key in ("pid", "lstart", "fence_token")}, f)
		os.replace(tmp, api.state_path("task-loop-pause.json"))

	def cmd_task_loop(args):
		"""task-loop start|stop|status|run: the optional background loop that pushes the master (inbox) while tasks wait or stall."""
		M = _main()
		sub = args[0] if args else "status"
		if sub in ("-h", "--help") or sub not in ("start", "stop", "status", "run"):
			print("usage: master.py task-loop start|stop|status  (start/stop need the verified master; run is internal)", file=sys.stderr)
			return 0 if sub in ("-h", "--help") else 2
		if sub == "run":
			lock = M.read_lock() or {}
			if not (lock.get("lstart") and lock.get("fence_token") and lock.get("provider")):
				print("skipped: unverified master")
				return 1
			fence = lock["fence_token"]
			interval = 60
			try:
				with M.lease(api.state_path("task-loop.lease"), 30, "task-loop", timeout=0):
					rec = {"pid": os.getpid(), "lstart": M.proc_start_time(os.getpid()), "fence_token": fence}
					with open(_pid_file(), "w", encoding="utf-8") as f:
						json.dump(rec, f)
					while True:
						lock = M.read_lock() or {}
						if lock.get("fence_token") != fence or M.owner_state(lock) != "alive":
							return 0
						try:
							skip, lines = _loop_snapshot(api, M, lock)
							for line in lines:
								if _notify_ok(line, 300):
									_post_master(line)
						except Exception as ex:
							print("task-loop: %s" % ex, file=sys.stderr)
						for _ in range(interval // 5):
							time.sleep(5)
							lock = M.read_lock() or {}
							if lock.get("fence_token") != fence or M.owner_state(lock) != "alive":
								return 0
			except TimeoutError:
				print("task loop already running")
				return 0
			finally:
				try:
					if json.loads(Path(_pid_file()).read_text(encoding="utf-8")).get("pid") == os.getpid():
						os.unlink(_pid_file())
				except (OSError, ValueError):
					pass
		owner = _loop_owner(M)
		if sub == "status":
			run = _loop_running()
			paused = _pause_state(api.state_path("task-loop-pause.json"), owner) if owner else None
			print("task loop: %s%s" % ("running pid %d" % run["pid"] if run else "not running",
			                          "; session paused" if paused else ""))
			return 0
		if not owner:
			print("skipped: unverified master")
			return 1
		if sub == "stop":
			_write_pause(owner)
			run = _loop_running()
			if run:
				M.terminate(run["pid"])
			print("task loop stopped and paused for this session (master.py task-loop start to resume)")
			return 0
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			if _loop_owner(M) != owner:
				print("skipped: master changed")
				return 1
			if _pause_state(api.state_path("task-loop-pause.json"), owner):
				os.unlink(api.state_path("task-loop-pause.json"))
		if _loop_running():
			print("task loop already running")
			return 0
		_spawn_loop()
		print("task loop started")
		return 0

	def on_prompt_loop(prompt, data):
		M = _main()
		owner = _loop_owner(M)
		if not owner:
			return None
		skip, lines = _loop_snapshot(api, M, owner)
		return lines or None

	def on_stop_loop(data):
		M = _main()
		owner = _loop_owner(M)
		if not owner:
			return None
		skip, lines = _loop_snapshot(api, M, owner)
		lines = [l for l in lines if _notify_ok("stop:" + l, 120)]
		return lines or None

	def on_master_claim(payload):
		"""Autostart after claim / handover-start unless paused, disabled, unverified or already running."""
		if os.environ.get("SESSION_MASTER_NO_TASK_LOOP"):
			return
		M = _main()
		lock = M.read_lock() or {}
		if not (lock.get("lstart") and lock.get("fence_token") and lock.get("provider")) or lock.get("fence_token") != payload.get("fence_token"):
			return
		if _pause_state(api.state_path("task-loop-pause.json"), lock) is not False or _loop_running():
			return
		settings = M.P.saved_settings(api.state_dir, M.CONFIG)
		if not M.P.context_limits(lock["provider"], M.CONFIG, settings)["task_loop_enabled"]:
			return
		try:
			_spawn_loop()
		except OSError:
			pass

	def cmd_t_reg(raw_args):
		usage = (
			'usage: master.py t-reg --title "short title" --est <duration> '
			'[--importance critical|high|medium|low] [--state idle|in_progress|blocked|review] '
			'[--pct 0..100] [--category C] [--source S] [--batch ID] [--by NAME] [--note "..."] "task description"'
		)
		args = list(raw_args)
		try:
			title = _pop_opt(args, "--title")
			est_raw = _pop_opt(args, "--est")
			imp_raw = _pop_opt(args, "--importance") or _pop_opt(args, "--priority") or "medium"
			state_raw = _pop_opt(args, "--state", "idle")
			pct_raw = _pop_opt(args, "--pct")
			category = _pop_opt(args, "--category")
			source = _pop_opt(args, "--source")
			batch = _pop_opt(args, "--batch")
			added = _pop_opt(args, "--added")
			actor = _pop_opt(args, "--by", "master")
			note = _pop_opt(args, "--note", "")
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n{usage}\n")
			return 2

		sep = bool(args) and args[0] == "--"	# F6: description after "--" may start with "-"
		if sep:
			del args[0]
		if not title or not est_raw or not args or (args[0].startswith("-") and not sep):
			sys.stderr.write(f"error: --title, --est, and task description are required\n{usage}\n")
			return 2

		try:
			est_sec = parse_duration(est_raw)
			norm_imp = normalize_importance(imp_raw)
			norm_state = normalize_state(state_raw)
			pct_val = int(pct_raw) if pct_raw is not None else None
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n")
			return 2

		# Delegate task creation to unmodified master.py t-add so ledger/open-tasks stay authoritative
		sub = [sys.executable, "-I", master_py, "t-add", "--title", title]
		if source:
			sub += ["--source", source]
		if added:
			sub += ["--added", added]
		if category:
			sub += ["--category", category]
		if batch:
			sub += ["--batch", batch]
		sub += (["--"] if sep else []) + [" ".join(args)]

		proc = subprocess.run(sub, capture_output=True, text=True)
		if proc.stdout:
			sys.stdout.write(proc.stdout)
		if proc.stderr:
			sys.stderr.write(proc.stderr)
		if proc.returncode != 0:
			return proc.returncode

		m = _ADDED_TASK_RE.search(proc.stdout or "")
		if not m:
			sys.stderr.write("error: could not parse task id from t-add output\n")
			return 1
		tid = int(m.group(1))

		conn = _db()
		view = upsert_task_progress(
			conn,
			tid,
			state=norm_state,
			importance=norm_imp,
			est_seconds=est_sec,
			progress_pct=pct_val,
			actor=actor,
			note=note,
			is_registration=True,
		)
		print(_format_task_line(view, title=title))
		return 0

	def cmd_t_est(raw_args):
		usage = (
			"usage: master.py t-est N [--est <dur> | --remaining <dur>] [--pct 0..100] "
			"[--importance critical|high|medium|low] [--state idle|in_progress|blocked|review|done|failed] "
			"[--by NAME] [--note '...']"
		)
		args = list(raw_args)
		if not args:
			sys.stderr.write(usage + "\n")
			return 2
		try:
			est_raw = _pop_opt(args, "--est")
			rem_raw = _pop_opt(args, "--remaining") or _pop_opt(args, "--rem")
			pct_raw = _pop_opt(args, "--pct")
			imp_raw = _pop_opt(args, "--importance") or _pop_opt(args, "--priority")
			state_raw = _pop_opt(args, "--state")
			actor = _pop_opt(args, "--by") or os.environ.get("SMK_ACTOR") or "agent"
			note = _pop_opt(args, "--note")
			if not args:
				raise ValueError("missing task id N")
			tid = _parse_task_id(args[0])
			if len(args) > 1 and note is None:
				note = " ".join(args[1:])
			if est_raw is not None and rem_raw is not None:
				raise ValueError("pass either --est (total) or --remaining, not both")
			est_sec = parse_duration(est_raw) if est_raw is not None else None
			rem_sec = parse_duration(rem_raw) if rem_raw is not None else None
			pct_val = int(pct_raw) if pct_raw is not None else None
			norm_imp = normalize_importance(imp_raw) if imp_raw is not None else None
			norm_state = normalize_state(state_raw) if state_raw is not None else None
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n{usage}\n")
			return 2

		if est_sec is None and rem_sec is None and pct_val is None and norm_imp is None and norm_state is None and note is None:
			sys.stderr.write(f"error: provide at least one of --est, --remaining, --pct, --importance, --state, or --note\n{usage}\n")
			return 2

		conn = _db()
		view = upsert_task_progress(
			conn,
			tid,
			state=norm_state,
			importance=norm_imp,
			est_seconds=est_sec,
			remaining_seconds=rem_sec,
			progress_pct=pct_val,
			actor=actor,
			note=note,
		)
		titles = _load_ledger_titles(project_dir)
		title = (titles.get(tid) or {}).get("title", "")
		print(_format_task_line(view, title=title))
		return 0

	def cmd_t_progress(raw_args):
		"""Print task progress (options --all, --json, --next, --history N); returns the exit code."""
		args = list(raw_args)
		show_all = "--all" in args
		as_json = "--json" in args
		next_only = "--next" in args
		args = [a for a in args if a not in ("--all", "--json", "--next")]
		try:
			hist_raw = _pop_opt(args, "--history")
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n")
			return 2

		conn = _db()
		titles = _load_ledger_titles(project_dir)

		if hist_raw is not None:
			try:
				tid = _parse_task_id(hist_raw)
			except ValueError as ex:
				sys.stderr.write(f"error: {ex}\n")
				return 2
			cur = conn.execute(
				"SELECT ts, actor, state, importance, progress_pct, est_seconds, remaining_seconds, note "
				"FROM task_progress_history WHERE task_id = ? ORDER BY id ASC",
				(tid,),
			)
			rows = cur.fetchall()
			if as_json:
				out = [
					{
						"ts": r[0],
						"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r[0])),
						"actor": r[1],
						"state": r[2],
						"importance": r[3] or "medium",
						"progress_pct": r[4],
						"est_seconds": r[5],
						"remaining_seconds": r[6],
						"note": r[7],
					}
					for r in rows
				]
				print(json.dumps(out, indent=2))
				return 0
			if not rows:
				print(f"T{tid}: no estimate/progress history recorded")
				return 0
			print(f"T{tid} history ({(titles.get(tid) or {}).get('title', '')}):")
			for ts, actor, st, imp, pct, est_s, rem_s, note in rows:
				tstr = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
				pstr = f"{pct:3d}%" if pct is not None else "  — "
				nstr = f" — {note}" if note else ""
				print(f"  {tstr} | {actor:16s} | {(imp or 'medium'):8s} | {st:11s} | {pstr} | est {format_duration(est_s):>7s} | rem {format_duration(rem_s):>7s}{nstr}")
			return 0

		stored = {r["task_id"]: r for r in _all_rows(conn)}
		all_ids = sorted(set(stored.keys()) | set(titles.keys()))
		now = time.time()
		views = []
		for tid in all_ids:
			meta = titles.get(tid)
			is_open = meta["open"] if meta is not None else (stored[tid]["state"] not in TERMINAL_STATES)
			if not show_all and not is_open:
				continue
			row = stored.get(tid) or {
				"task_id": tid,
				"state": "idle" if is_open else "done",
				"importance": "medium",
				"progress_pct": 0 if is_open else 100,
				"est_seconds": None,
				"initial_est_seconds": None,
				"accumulated_seconds": 0.0,
				"started_at": None,
				"completed_at": None,
				"updated_at": now,
				"updated_by": "ledger",
				"note": "",
			}
			v = compute_view(row, now=now)
			v["title"] = (meta or {}).get("title", "")
			v["open"] = is_open
			views.append(v)

		# Order by importance descending (critical > high > medium > low), then oldest task id first
		views.sort(key=lambda v: (0 if v["open"] else 1, -v["importance_rank"], v["task_id"]))

		if next_only:
			paused = lambda v: str((titles.get(v["task_id"]) or {}).get("ledger_status", "")).lower().startswith("paused")
			pending = [v for v in views if v["open"] and v["state"] == "idle" and not paused(v)]
			if not pending:
				pending = [v for v in views if v["open"] and v["state"] not in TERMINAL_STATES and not paused(v)]
			views = pending[:1]

		if as_json:
			print(json.dumps(views, indent=2))
			return 0
		if not views:
			print("no tasks to display")
			return 0
		for v in views:
			print(_format_task_line(v, title=v["title"]))
		if show_all:
			cal = [v for v in views if v["state"] == "done" and (v.get("initial_est_seconds") or 0) > 0 and (v.get("elapsed_seconds") or 0) > 0]
			if len(cal) >= 2:
				tot_est = sum(v["initial_est_seconds"] for v in cal)
				tot_act = sum(v["elapsed_seconds"] for v in cal)
				ratio_pct = int(round(tot_act * 100.0 / tot_est)) if tot_est else 100
				print(f"calibration: actuals avg {ratio_pct}% of initial estimates across {len(cal)} done task(s) "
				      f"({format_duration(tot_act)} actual vs {format_duration(tot_est)} est)")
		return 0

	def on_t_add(payload):
		tid = payload.get("id")
		if tid is None:
			return
		text = payload.get("text") or ""
		est_sec = None
		m = _INLINE_EST_RE.search(text)
		if m:
			raw = (m.group(1) or m.group(2) or "").strip()
			try:
				est_sec = parse_duration(raw)
			except ValueError:
				est_sec = None
		imp_val = "medium"
		mi = _INLINE_IMP_RE.search(text)
		if mi:
			raw_i = (mi.group(1) or mi.group(2) or "").strip()
			try:
				imp_val = normalize_importance(raw_i) or "medium"
			except ValueError:
				imp_val = "medium"
		conn = _db()
		if _get_row(conn, tid) is None:
			upsert_task_progress(
				conn,
				tid,
				state="idle",
				importance=imp_val,
				est_seconds=est_sec,
				actor="master",
				note="",
				is_registration=True,
			)

	def _truncate_note(text, limit=160):
		"""Truncate TEXT cleanly on a word boundary instead of clipping mid-word."""
		s = " ".join(str(text or "").split())
		if len(s) <= limit:
			return s
		cut = s[:limit].rsplit(" ", 1)[0]
		return (cut if len(cut) >= limit // 2 else s[:limit]).rstrip(" ,;:-") + "…"


	def on_t_status(payload):
		tid = payload.get("id")
		if tid is None:
			return
		txt = str(payload.get("text") or "").strip()
		low = txt.lower()
		new_state = None
		if low.startswith(("doing", "working", "in_progress", "in progress", "started", "active")):
			new_state = "in_progress"
		elif low.startswith(("blocked", "waiting", "hold", "paused")):
			new_state = "blocked"
		elif low.startswith(("review", "verifying", "testing")):
			new_state = "review"
		conn = _db()
		upsert_task_progress(
			conn,
			tid,
			state=new_state,
			actor="master",
			note=_truncate_note(txt, 160),
		)

	def on_t_done(payload):
		tid = payload.get("id")
		if tid is None:
			return
		conn = _db()
		upsert_task_progress(
			conn,
			tid,
			state="done",
			actor="master",
			note=_truncate_note(payload.get("text") or "", 160),
		)

	def on_ledger_event(payload):
		if payload.get("kind") == "t" and payload.get("type") == "reopen":
			upsert_task_progress(_db(), payload["id"], state="idle", reopened=True, note="Reopened")

	def on_agent_add(payload):
		tasks = payload.get("tasks") or []
		agent = payload.get("agent") or "agent"
		if not tasks:
			return
		conn = _db()
		for tid in tasks:
			row = _get_row(conn, tid)
			if row is None or row.get("state") == "idle":
				upsert_task_progress(
					conn,
					tid,
					state="in_progress",
					actor=agent,
					note=f"started by {agent}",
				)

	def on_agent_done(payload):
		_db()	# T83: reconcile (registry already marks the agent done before this event)

	def status_summary():
		conn = _db()
		titles = _load_ledger_titles(project_dir)
		stored = {r["task_id"]: r for r in _all_rows(conn)}
		now = time.time()
		active = []
		for tid in sorted(stored):
			meta = titles.get(tid)
			if meta is not None and not meta["open"]:
				continue
			v = compute_view(stored[tid], now=now)
			if v["state"] in TERMINAL_STATES:
				continue
			active.append(v)
		active.sort(key=lambda v: (-v["importance_rank"], v["task_id"]))
		parts = []
		for v in active:
			eta = f"OVERDUE +{format_duration(abs(v['remaining_seconds']))}" if v["overdue"] else (
				f"ETA {v['eta_display']}" if v["eta_epoch"] else f"est {format_duration(v['est_seconds'])}"
			)
			parts.append(f"T{v['task_id']}[{v['importance']}]:{v['state']} {v['progress_pct']}% ({eta})")
		if not parts:
			return None
		return "tasks (by importance): " + " | ".join(parts)

	def brief_pitfall(job, _model, _board):
		return (
			f"Task progress & ETA: update your linked task estimate/status as you work via "
			f"`python3 -I session-master-kit/master.py t-est <N> --state in_progress --pct <0-100> "
			f"--remaining <dur> --by {job} --note \"<milestone>\"` (safe for sub-agents; writes to plugin DB only)."
		)

	api.command(
		"t-reg",
		cmd_t_reg,
		help="register a new task with an initial time estimate, importance, and status (wraps t-add)",
		args='--title T --est DUR [--importance critical|high|medium|low] [--state S] [--pct P] [--category C] "TASK"',
		min_args=1,
	)
	api.command(
		"t-est",
		cmd_t_est,
		help="update a task's time estimate, remaining time, importance, progress %, or status (master or sub-agent)",
		args="N [--est DUR | --remaining DUR] [--importance I] [--pct 0..100] [--state S] [--by NAME] [--note TEXT]",
		min_args=1,
	)
	api.command(
		"t-progress",
		cmd_t_progress,
		help="show tasks ordered by importance with progress bars, status, elapsed/remaining time, and ETA",
		args="[--all] [--json] [--next] [--history N]",
		min_args=0,
	)
	api.command("task-loop-check", cmd_loop_check, args="[--pause | --resume]", help="check pending tasks and 5-minute progress stalls once using local quota")
	api.command("task-loop", cmd_task_loop, args="start | stop | status", help="background loop that pushes the master (inbox) about pending and stalled tasks; stop = switch off for this session")
	api.on_prompt(on_prompt_loop)
	api.on_stop(on_stop_loop)
	api.on("master_claim", on_master_claim)
	api.on("t_add", on_t_add)
	api.on("t_status", on_t_status)
	api.on("t_done", on_t_done)
	api.on("ledger_event", on_ledger_event)
	api.on("agent_add", on_agent_add)
	api.on("agent_done", on_agent_done)
	api.on_status(status_summary)
	api.brief_pitfalls(brief_pitfall)
