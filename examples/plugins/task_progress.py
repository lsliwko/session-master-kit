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
import signal
import subprocess
import sys
import time
from pathlib import Path

version = "1.0.0"

CANONICAL_STATES = ("idle", "in_progress", "blocked", "review", "done", "failed")
ACTIVE_STATES = frozenset(("in_progress", "review"))
TIMED_STATES = frozenset(("in_progress",))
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
	"""Return the canonical importance name for RAW (default: medium)."""
	if raw is None:
		return None
	key = str(raw).strip().lower()
	if key in IMPORTANCE_ALIASES:
		return IMPORTANCE_ALIASES[key]
	raise ValueError(f"unknown importance '{raw}' (expected one of: critical, high, medium, low, or P0..P3)")


def importance_rank(imp):
	"""Return the sort rank of an importance name."""
	return IMPORTANCE_RANKS.get((imp or "medium").lower(), 2)


def normalize_state(raw):
	"""Return the canonical task state for RAW."""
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
	"""Format SECONDS as a short duration (e.g. 1h05m)."""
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
	"""Return a text progress bar of WIDTH characters for PCT percent."""
	p = max(0, min(100, int(round(pct))))
	filled = int(round(p * width / 100.0))
	return "[" + ("#" * filled) + ("-" * (width - filled)) + "]"


def _init_db(conn):
	"""Create the tables of the progress database."""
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
	if not (_has_cols(conn, "task_progress") and _has_cols(conn, "task_progress_history")):
		conn.execute("BEGIN IMMEDIATE")	# check + ALTER in one write transaction: a second opener waits and then sees the new columns
		try:
			_upgrade_schema(conn)
			conn.execute("COMMIT")
		except Exception:
			conn.execute("ROLLBACK")
			raise
	conn.execute("CREATE INDEX IF NOT EXISTS idx_tph_task ON task_progress_history(task_id, ts)")
	_remove_review_time(conn)


def _remove_review_time(conn):
	"""Subtract review spans accrued by older versions once, within the current attempt."""
	if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
		return
	conn.execute("BEGIN IMMEDIATE")
	try:
		if conn.execute("PRAGMA user_version").fetchone()[0] < 1:
			review = {}
			previous = {}
			estimates = {}
			for tid, ts, state, note, est, remaining in conn.execute(
				"SELECT task_id, ts, state, note, est_seconds, remaining_seconds FROM task_progress_history ORDER BY task_id, ts, id"
			):
				if state == "idle" and note in ("Reopened", "Resumed"):
					review.pop(tid, None)
				elif tid in previous and previous[tid][1] == "review":
					review[tid] = review.get(tid, 0) + max(0, ts - previous[tid][0])
					# A first estimate entered as whole-minute remaining work left an odd-second total.
					if (previous[tid][2] is None and est and remaining and est % 60 and remaining % 60 == 0
							and est - remaining >= round(review[tid])):
						estimates[tid] = (est, est - round(review[tid]))
				previous[tid] = (ts, state, est)
			conn.executemany(
				"UPDATE task_progress SET accumulated_seconds = MAX(0, accumulated_seconds - ?) WHERE task_id = ?",
				[(seconds, tid) for tid, seconds in review.items()],
			)
			conn.execute("UPDATE task_progress SET started_at = NULL, eta_epoch = NULL WHERE state = 'review'")
			conn.executemany(
				"UPDATE task_progress SET est_seconds = ?, initial_est_seconds = ? "
				"WHERE task_id = ? AND est_seconds = ? AND initial_est_seconds = ?",
				[(fixed, fixed, tid, old, old) for tid, (old, fixed) in estimates.items()],
			)
			conn.execute("PRAGMA user_version = 1")
		conn.execute("COMMIT")
	except Exception:
		conn.execute("ROLLBACK")
		raise


def _has_cols(conn, table):
	"""True when TABLE has the importance and progress_is_explicit columns."""
	return {"importance", "progress_is_explicit"} <= {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}


def _upgrade_schema(conn):
	"""Add the columns that databases created before importance/progress provenance lack."""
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


def _row_to_dict(cur, row):
	"""Convert a database ROW to a dict."""
	if row is None:
		return None
	cols = [d[0] for d in cur.description]
	return dict(zip(cols, row))


def _get_row(conn, task_id):
	"""Return the progress row of TASK_ID, or None."""
	cur = conn.execute("SELECT * FROM task_progress WHERE task_id = ?", (int(task_id),))
	return _row_to_dict(cur, cur.fetchone())


def _all_rows(conn):
	"""Return every progress row ordered by task id."""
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

	running = started_at is not None and state in TIMED_STATES
	elapsed = acc + (max(0.0, now - float(started_at)) if running else 0.0)
	has_elapsed_basis = running or acc > 0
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
			if remaining_f < 0 and state != "review":
				overdue = True
			if running:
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


def upsert_task_progress(conn, task_id, **kw):
	"""Insert or update the progress row of a task and return the new row; the row is read inside the write transaction."""
	conn.execute("BEGIN IMMEDIATE")
	try:
		return _upsert_task_progress(conn, task_id, **kw)
	except Exception:
		if conn.in_transaction:
			conn.execute("ROLLBACK")
		raise


def _upsert_task_progress(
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
	"""Insert or update the progress row of a task and return the new row."""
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
	if prev_state in TIMED_STATES and started_at is not None:
		acc += max(0.0, now - float(started_at))
		started_at = now

	if new_state in TIMED_STATES:
		if started_at is None:
			started_at = now
		completed_at = None
	elif new_state in TERMINAL_STATES:
		started_at = None
		completed_at = now
	else:
		# Idle, blocked and review pause the work clock.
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
	if new_state in TIMED_STATES and new_est is not None:
		rem_calc = float(new_est) - acc
		eta_epoch = now + rem_calc
		if rem_for_hist is None:
			rem_for_hist = int(round(rem_calc))
	elif new_state == "done":
		eta_epoch = completed_at
		rem_for_hist = 0
	elif new_est is not None and rem_for_hist is None:
		rem_for_hist = max(0, int(round(float(new_est) - acc)))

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


def _status_final_line(project_dir, path, states="DONE|FAILED|PARTIAL"):
	"""The latest STATUS when it names one of STATES."""
	if not path:
		return None
	p = path if os.path.isabs(path) else os.path.join(project_dir, path)
	line = _pc().latest_agent_status(p)
	return line if line and re.match(r"^STATUS: (%s)\b" % states, line) else None


def _num(val, default=None):
	"""VAL as a finite float, else DEFAULT: a corrupt number in a state file never crashes the loop."""
	if isinstance(val, bool):
		return default
	try:
		out = float(val)
	except (TypeError, ValueError):
		return default
	return out if out == out and abs(out) != float("inf") else default


def _epoch_of(raw):
	"""Epoch seconds of a registry time stamp (a number or local "%Y-%m-%d %H:%M:%S"), else None."""
	if isinstance(raw, (int, float)) and not isinstance(raw, bool):
		return _num(raw)
	try:
		return time.mktime(time.strptime(str(raw), "%Y-%m-%d %H:%M:%S"))
	except (ValueError, OverflowError):
		return None


def _read_json(path):
	"""The JSON content of PATH, or None when it is missing, unreadable or corrupt."""
	try:
		with open(path, encoding="utf-8") as f:
			return json.load(f)
	except (OSError, ValueError, UnicodeDecodeError):
		return None


def _pc():
	"""The shared platform_compat module (loaded by master.py; loaded from the kit folder when run on its own)."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util
		up = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))	# the kit folder, or examples/ in a kit checkout
		path = next(p for p in (os.path.join(up, "platform_compat.py"),
		                        os.path.join(os.path.dirname(up), "session-master-kit", "platform_compat.py")) if os.path.isfile(p))
		spec = importlib.util.spec_from_file_location("smk_platform_compat", path)
		mod = importlib.util.module_from_spec(spec)
		sys.modules["smk_platform_compat"] = mod
		spec.loader.exec_module(mod)
	return mod


def _write_json(path, data):
	"""Write DATA to PATH atomically; a damaged old file is backed up first; raises OSError when that fails or the old file cannot be
	read (state_files.write_json)."""
	_pc().state_files().write_json(path, data, fsync=False)


def _tasks_of(entry):
	"""The task ids linked to a registry ENTRY; a missing or corrupt `tasks` field gives []."""
	raw = entry.get("tasks") if isinstance(entry, dict) else None
	return [t for t in raw if isinstance(t, int) and not isinstance(t, bool)] if isinstance(raw, list) else []


def _agent_entries(procs_path):
	"""All agent entries of the registry (procs.json, kind "agent"); an unreadable or corrupt registry gives []."""
	data = _read_json(procs_path)
	return [e for e in data if isinstance(e, dict) and e.get("kind") == "agent"] if isinstance(data, list) else []


def _agent_final(entry, project_dir):
	"""The final status line of a registered agent (registry field or its status file), else None."""
	final = entry.get("final")
	if final:
		return str(final)
	status = entry.get("status")
	return _status_final_line(project_dir, status) if isinstance(status, str) else None


def _agent_handoff(entry, project_dir):
	"""True when a registry ENTRY's latest STATUS is HANDOFF and it waits for a successor."""
	status = entry.get("status")
	return not (entry.get("archived") or entry.get("done")) and isinstance(status, str) and bool(_status_final_line(project_dir, status, "HANDOFF"))


def _handoff_lines(agents, titles, project_dir):
	"""One line per agent in the handoff state whose job is still open (no linked task, or an open one): start its successor."""
	lines = []
	for e in agents:
		job, linked = e.get("agent") or e.get("agent_id"), _tasks_of(e)
		open_ids = [t for t in linked if (titles.get(t) or {}).get("open")]
		if job and (open_ids or not linked) and _agent_handoff(e, project_dir):
			lines.append("agent %s handed off at its context limit%s: record its tokens (master.py agent-done %s --tokens N), then start its "
			             "successor: master.py brief %s --continue" % (
			             	job, "; %s still open" % ", ".join("T%d" % t for t in open_ids) if open_ids else "", job, job))
	return lines


def _agent_running(entry, project_dir):
	"""True while a registry ENTRY still runs: not archived, done, ended or orphaned, and no final or handoff STATUS line."""
	return not (entry.get("archived") or entry.get("done") or entry.get("ended") or entry.get("orphaned")
	            or _agent_final(entry, project_dir) or _agent_handoff(entry, project_dir))


def _mark_orphans(agents, project_dir, alive_fn):
	"""AGENTS with `orphaned: True` added to each unfinished entry whose owner session is gone (ALIVE_FN(entry) is False, as
	master_state.proc_alive). Entries without a session pid, and checks that raise, count as alive."""
	if not callable(alive_fn):
		return agents
	out = []
	for e in agents:
		if e.get("pid") is not None and _agent_running(e, project_dir):
			try:
				gone = not alive_fn(e)
			except Exception:
				gone = False
			if gone:
				e = dict(e, orphaned=True)
		out.append(e)
	return out


def _orphan_lines(agents, running, titles):
	"""Nudge lines for orphaned agents (session gone before a final STATUS) with a linked open task no running agent works on."""
	busy = {t for e in running for t in _tasks_of(e)}
	lines = []
	for e in agents:
		job = e.get("agent") or e.get("agent_id")
		open_ids = [t for t in _tasks_of(e) if (titles.get(t) or {}).get("open") and t not in busy]
		if e.get("orphaned") and not e.get("archived") and job and open_ids:
			lines.append("agent %s orphaned (its session ended without a final STATUS); %s still open: read its status file, "
			             "then agent-done it and restart or t-done the task" % (job, ", ".join("T%d" % t for t in open_ids)))
	return lines


def _agent_named(entry, name):
	"""True when NAME is the job name or the agent id of a registry ENTRY."""
	return bool(name) and name in (entry.get("agent"), entry.get("agent_id"))


def _newest_mtime(directory, limit=200):
	"""Newest mtime of DIRECTORY and of the entries in it and one level below (at most LIMIT entries scanned); None when unreadable."""
	best, seen = None, 0
	try:
		stack = [(directory, 0)]
		while stack:
			path, depth = stack.pop()
			best = max(best or 0, os.path.getmtime(path))
			if depth > 1:
				continue
			with os.scandir(path) as it:
				for entry in it:
					seen += 1
					if seen > limit:
						return best
					best = max(best, entry.stat().st_mtime)
					if depth == 0 and entry.is_dir(follow_symlinks=False):
						stack.append((entry.path, 1))
	except (OSError, ValueError):
		pass
	return best


def _agent_activity(entry, project_dir):
	"""Last sign of life of an agent: the newest of its status, log, transcript and output file mtimes, the newest file mtime of its
	work dir (registry `cache`/`workdir`, or the env template TASK_LOOP_WORK_DIR with {job}; top level + 1 level, max 200
	entries) and its registration time; None when none is known."""
	times = [_epoch_of(entry.get("added"))]
	for key in ("status", "log", "transcript", "output"):
		path = entry.get(key)
		if isinstance(path, str) and path:
			try:
				times.append(os.path.getmtime(path if os.path.isabs(path) else os.path.join(project_dir, path)))
			except (OSError, ValueError):
				pass
	dirs = [entry.get(k) for k in ("cache", "workdir", "work_dir")]
	template = os.environ.get("TASK_LOOP_WORK_DIR")
	if template and entry.get("agent"):
		dirs.append(template.replace("{job}", str(entry["agent"])))
	for d in dirs:
		if isinstance(d, str) and d:
			times.append(_newest_mtime(os.path.expanduser(d if os.path.isabs(os.path.expanduser(d)) else os.path.join(project_dir, d))))
	times = [t for t in times if t is not None]
	return max(times) if times else None


_REVIEW_REPORT = re.compile(r"^\s*(?:(?:[-*]|#{1,6})\s+)?(?:\*\*)?(?:DONE:\s*)?"
                            r"(?:final report|(?:[^.;:!?]+? (?:is|are) )?ready for review)\b", re.I)


def _completion_text(entry, project_dir, ends_with_report):
	"""Look for a final status or report in the current output block."""
	if _agent_final(entry, project_dir):
		return True
	for key in ("status", "output", "log"):
		value = entry.get(key)
		if not isinstance(value, str) or not value:
			continue
		try:
			with open(os.path.join(project_dir, value), "rb") as f:
				size = f.seek(0, os.SEEK_END)
				if f.seek(max(0, size - 16384)):
					f.readline()
				lines = [line for line in f.read().decode("utf-8", "replace").splitlines() if line.strip()]
		except (OSError, ValueError):
			continue
		last_status = max((i for i, line in enumerate(lines) if line.startswith("STATUS:")), default=-1)
		lines = lines[last_status + 1:]
		if any(_REVIEW_REPORT.match(line) for line in lines[-30:]) or ends_with_report(lines):
			return True
	return False


def _completion_nudges(agents, project_dir, master, now, quiet):
	"""Suggest checking quiet, unclosed agents with evidence of completion."""
	nudges = {}
	ends_with_report = getattr(master, "_ends_with_report", lambda lines: False)
	for e in agents:
		job = e.get("agent") or e.get("agent_id")
		if not job or any(e.get(k) for k in ("done", "ended", "archived", "orphaned", "idle")) or _agent_handoff(e, project_dir):
			continue
		activity = _agent_activity(e, project_dir)
		stopped = e.get("native_stop")
		if isinstance(stopped, dict):
			transcript = stopped.get("transcript")
			if isinstance(transcript, str) and transcript:
				try:
					activity = max(activity or 0, os.path.getmtime(transcript))
				except OSError:
					continue
		attempt = _num(stopped.get("time")) if isinstance(stopped, dict) else None
		exit_time = _num(e.get("worker_exit"))
		native_end = attempt is not None and (activity is None or activity <= attempt)
		last = max((v for v in (activity, attempt if native_end else None, exit_time) if v is not None), default=None)
		if last is None or now - last < quiet:
			continue
		ended = exit_time is not None or (native_end and not e.get("worker_pid"))
		pid = e.get("worker_pid") or e.get("pid")
		if pid is not None and not ended:
			start = e.get("worker_lstart") if e.get("worker_pid") else e.get("lstart")
			if master.owner_state({"pid": pid, "lstart": start}) != "dead":
				continue
			ended = True
		if ended or _completion_text(e, project_dir, ends_with_report):
			nudges[job] = f"agent {job} may have finished: read its output, then run master.py agent-done {job} if complete"
	return nudges


def _run_starter(conn, tid):
	"""The actor that started the current active run of task TID: the oldest entry of the newest unbroken run of active states in
	its history. None when the history does not end in an active state."""
	starter = None
	for actor, state in conn.execute(
		"SELECT actor, state FROM task_progress_history WHERE task_id = ? ORDER BY ts DESC, id DESC", (int(tid),)):
		if state not in ACTIVE_STATES:
			break
		starter = actor
	return starter


def reconcile_owners(conn, procs_path, project_dir, titles=None, now=None):
	"""T83: an in_progress task goes back to idle ("AGENT finished (STATUS ...); task still open") when no linked agent runs any more
	(linked: the task is in the agent's `tasks`, or the agent wrote the row) and either the row's owner (updated_by) is one of
	those finished agents, or a finished agent started the current in_progress run (task history) and the master only wrote
	status texts since. Never touches done tasks or a run the master or the user started. -> the reverted task ids."""
	rows = [r for r in _all_rows(conn) if r.get("state") == "in_progress"]
	if not rows:
		return []
	agents = _agent_entries(procs_path)
	if not agents:
		return []
	changed = []
	for r in rows:
		tid, owner = r["task_id"], str(r.get("updated_by") or "")
		meta = (titles or {}).get(tid)
		if meta is not None and not meta["open"]:
			continue
		own = [e for e in agents if _agent_named(e, owner)]
		if not own:
			starter = _run_starter(conn, tid)
			own = [e for e in agents if _agent_named(e, starter)]
			if not own:
				continue
			owner = starter
		if any(_agent_running(e, project_dir) or _agent_handoff(e, project_dir) for e in own + [e for e in agents if tid in _tasks_of(e)]):
			continue
		fin = next((_agent_final(e, project_dir) for e in reversed(own) if _agent_final(e, project_dir)), None) or "STATUS: DONE (agent-done)"
		upsert_task_progress(conn, tid, state="idle", actor=owner, note=f"{owner} finished ({fin}); task still open", now=now)
		changed.append(tid)
	return changed


def _pop_opt(args, flag, default=None):
	"""Remove FLAG and its value from ARGS and return the value (or DEFAULT)."""
	if flag in args:
		i = args.index(flag)
		if i + 1 >= len(args):
			raise ValueError(f"missing value after {flag}")
		val = args[i + 1]
		del args[i:i + 2]
		return val
	return default


def _parse_task_id(raw):
	"""Return the task number of RAW such as `T12`."""
	s = str(raw).strip().upper()
	if s.startswith("T"):
		s = s[1:]
	if not s.isdigit():
		raise ValueError(f"invalid task id '{raw}' (expected integer or T<n>)")
	return int(s)


def _tasks_md(project_dir, master=None):
	"""The tasks view the kit writes: $MASTER_TASKS_FILE, else the `tooling.tasks_file` setting of the running master.py, else
	docs/open-tasks.md under PROJECT_DIR (the same order as the kit's ledger)."""
	env = os.environ.get("MASTER_TASKS_FILE")
	if env:
		return env
	try:
		main = master or sys.modules.get("__main__")
		rel = (getattr(main, "TOOLING", None) or {}).get("tasks_file")
		if isinstance(rel, str) and rel:
			return os.path.join(getattr(main, "REPO", None) or project_dir, rel)
	except Exception:
		pass
	return os.path.join(project_dir, "docs", "open-tasks.md")


def _load_ledger_titles(project_dir, master=None):
	"""Read the task view, refreshing statuses in memory when a kit upgrade can satisfy a version wait."""
	tasks_md = _tasks_md(project_dir, master)
	out = {}
	if not os.path.exists(tasks_md):
		return out
	section = "open"
	cur_id = None
	has_version_wait = False
	with open(tasks_md, encoding="utf-8", errors="replace") as f:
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
			elif cur_id is not None and s.startswith("- Only provider:"):
				out[cur_id]["only_provider"] = s[len("- Only provider:"):].strip().lower()
			elif cur_id is not None and s.startswith("- After: ") and "version " in s and section == "open":
				has_version_wait = True
			elif cur_id is not None and s.startswith(("- Task: Files: ", "  Files: ")):
				files = out[cur_id].setdefault("files", [])
				files.extend(p.strip() for p in s.split("Files: ", 1)[1].split(",") if p.strip())
	main = master or sys.modules.get("__main__")
	if has_version_wait and callable(getattr(main, "t_load", None)):
		for block in main.t_load()[1]:
			if main.t_num(block) in out:
				out[main.t_num(block)]["ledger_status"] = main.q_field(block, "Status")
	return out


def _unusable_providers(titles, master, state_dir, master_provider):
	"""{provider: reason} of the providers named by a task's `- Only provider:` line that cannot be used now (local snapshots only)."""
	out = {}
	for prov in {m.get("only_provider") for m in titles.values() if isinstance(m, dict) and m.get("only_provider")}:
		try:
			ok, why = master._submod("provider_quota").provider_usable(prov, state_dir, master.CONFIG, master_provider=master_provider)
		except Exception:
			continue
		if not ok:
			out[prov] = why
	return out


def _format_task_line(view, title=""):
	"""Format one task VIEW as a status line."""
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
	"""Return the session that owns the loop (observing only, never electing)."""
	lock = master.read_lock()
	if not lock or not lock.get("lstart") or not lock.get("fence_token") or not lock.get("provider"):
		return None
	if master.owner_state(lock) != "alive" or master._owner_mismatch(lock, master.session_pid()):
		return None
	return lock


def _loop_quota(state, provider, config, settings, now):
	"""True when the loop may push work for `provider`. A fresh local snapshot (cache file or quota override) decides when there
	is one. Without one, a provider that has a snapshot source (Provider.QUOTA_CACHE) or `task_loop.require_quota: true`
	(strict mode) gives False; otherwise (no snapshot source, or `require_quota: false`) only local signals (Provider.quota_offline,
	e.g. an active rate-limit marker in the provider's transcripts) block. Never starts a provider CLI or a network probe."""
	path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "provider_quota.py")
	spec = importlib.util.spec_from_file_location("task_loop_quota", path)
	pq = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(pq)
	prov = pq.P.get_provider(provider)	# None for a provider outside the registry (a plugin provider): generic checks only
	threshold = pq.resolve_thresholds(config, settings)["block_below_pct"]
	snapshot = _loop_quota_snapshot(pq, prov, state, provider, config, threshold, now)
	if snapshot is not None:
		return snapshot
	raw = (config or {}).get("task_loop") if isinstance(config, dict) else None
	require = raw.get("require_quota") if isinstance(raw, dict) else None
	if require is True or (require is not False and prov is not None and prov.QUOTA_CACHE):
		return False
	try:
		probe = prov.quota_offline(pq, now) if prov is not None else pq._probe_recent_rate_limit_errors(provider, now=now)
	except Exception:
		return False
	pct = probe.get("remaining_pct") if isinstance(probe, dict) else None
	return pct is None or (type(pct) in (int, float) and threshold < pct)


def _loop_quota_snapshot(pq, prov, state, provider, config, threshold, now):
	"""True/False from a fresh local quota snapshot (Provider.quota_snapshot cache file, else a quota override), None when there is none."""
	try:
		exists, fresh, pct = prov.quota_snapshot(state, config, now) if prov is not None else (False, False, None)
		if exists:
			if not fresh:
				return None
		else:
			data = pq.load_quota_overrides(state).get(provider, {})
			if not 0 <= now - data["updated_epoch"] < 300 or (data.get("resets_epoch") and data["resets_epoch"] <= now):
				return None
			pct = data["remaining_pct"]
		return type(pct) in (int, float) and threshold < pct <= 100
	except (OSError, ValueError, TypeError, KeyError, AttributeError):
		return None


LOOP_DEFAULTS = {"max_parallel": 0, "stop_gap_seconds": 30, "inbox_gap_seconds": 120, "interval_seconds": 30, "stall_seconds": 1200,
                 "repeat_seconds": 1800, "completion_quiet_seconds": 300, "unhandled_answer_seconds": 600}
WARN_GAP_SECONDS = 1800	# a "task loop warning" / "task loop error" line repeats at most this often
HEAL_GAP_SECONDS = 60	# the prompt hook restarts a missing or hung loop at most this often


_CFG_SEEN = {}

def _reload_config(M):
	"""Reload M.CONFIG in place when a config file changed (mtime) since the last round, so a running loop sees new settings."""
	try:
		paths = M.config_paths()
		sig = tuple((p, os.path.getmtime(p) if os.path.exists(p) else None) for p in paths)
		if _CFG_SEEN.setdefault("sig", sig) != sig:
			fresh = M.load_config()
			M.CONFIG.clear()
			M.CONFIG.update(fresh)
			_CFG_SEEN["sig"] = sig
	except Exception:
		pass


def _loop_settings(config):
	"""The `task_loop.*` settings from the kit config dict: max_parallel, stop_gap_seconds, inbox_gap_seconds (first repeat of an
	inbox post), repeat_seconds (repeat of an unchanged inbox post), interval_seconds and stall_seconds. Zero max_parallel means
	unlimited. Completion nudges can be switched off and have their own quiet period. Unhandled answers use unhandled_answer_seconds."""
	raw = (config or {}).get("task_loop") if isinstance(config, dict) else None
	raw = raw if isinstance(raw, dict) else {}
	out = {}
	for key, default in LOOP_DEFAULTS.items():
		val = raw.get(key)
		ok = isinstance(val, (int, float)) and not isinstance(val, bool) and 0 < val < float("inf")
		out[key] = (int(val) if key == "max_parallel" else val) if ok and (key != "max_parallel" or val >= 1) else default
	out["completion_nudges"] = raw.get("completion_nudges") is not False
	return out


def _nudge_answers(M, fence, now, age):
	"""Post due answer reminders under the same guard as inbox acknowledgement."""
	ledger = M._submod("ledger")
	if not ledger.unhandled_answers():
		return
	with open(M.GUARD, "a+") as guard:
		M.lock_ex(guard)
		if (M.read_lock() or {}).get("fence_token") != fence:
			return
		posts, cursor = M.read_inbox()
		unread = {p.get("answer_id") for p in posts[cursor:] if "answer_reminder_at" not in p}
		last = {p["answer_id"]: p["answer_reminder_at"] for p in posts
		        if isinstance(p.get("answer_id"), str) and isinstance(p.get("answer_reminder_at"), (int, float))}
		reminders = []
		for ev in ledger.unhandled_answers():
			ref = ev["answer_id"]
			answered = ledger._epoch(ev.get("answered_at"))
			if (ref in unread or answered is None or now - answered < age
			        or now - last.get(ref, float("-inf")) < M.ANSWER_REMINDER_REPEAT_SECONDS):
				continue
			reminders.append({"ts": ledger.ts_now(), "from": "task-loop", "pid": os.getpid(), "fence": fence,
			                  "project_id": ev.get("project_id", "home"), "text": ledger.answer_warning(ev),
			                  "answer_id": ref, "answer_reminder_at": now})
		if reminders:
			M.PC.state_files().append_jsonl(M.INBOX, reminders, ensure_ascii=False)


def _agent_registry(procs_path, project_dir, agents=None):
	"""-> (running, finished): registered agents (procs.json, kind "agent"; or the given AGENTS entries) that still run, and those
	with a final STATUS line that are not archived. Unreadable registry -> ([], [])."""
	agents = _agent_entries(procs_path) if agents is None else agents
	running, finished = [], []
	for e in agents:
		if e.get("archived"):
			continue
		if _agent_final(e, project_dir):
			finished.append(e)
		elif _agent_running(e, project_dir):
			running.append(e)
	return running, finished


def _rows_by_id(rows):
	"""Progress rows keyed by task id (rows without an id are skipped)."""
	return {row["task_id"]: row for row in rows or () if isinstance(row, dict) and row.get("task_id") is not None}


def _finished_lines(finished, running, titles, rows):
	"""Nudge lines for finished agents whose linked task is still open, idle or active, and has no running agent (so nobody works
	on it; a blocked or terminal progress state gets no nudge)."""
	progress = _rows_by_id(rows)
	busy = {t for e in running for t in _tasks_of(e)}
	lines = []
	for e in finished:
		job = e.get("agent") or e.get("agent_id")
		open_ids = [t for t in _tasks_of(e) if (titles.get(t) or {}).get("open") and t not in busy
		            and progress.get(t, {}).get("state", "idle") in ACTIVE_STATES | {"idle"}]
		if job and open_ids:
			lines.append("agent %s finished; %s still open: review its report, t-done or start the follow-up" % (
				job, ", ".join("T%d" % t for t in open_ids)))
	return lines


def _linked_agents(tid, row, meta, agents):
	"""Registry entries linked to task TID: the task is in their `tasks`, they wrote its progress ROW (updated_by), or their job
	name (4+ characters) appears in the ledger status or the progress note."""
	owner = str(row.get("updated_by") or "")
	text = "%s\n%s" % ((meta or {}).get("ledger_status") or "", row.get("note") or "")
	out = []
	for e in agents:
		job = e.get("agent")
		if tid in _tasks_of(e) or _agent_named(e, owner) or (isinstance(job, str) and len(job) >= 4 and job in text):
			out.append(e)
	return out


HELD_STATUS = ("blocked", "waiting", "hold", "on hold", "on_hold", "paused", "done", "closed")
NOT_STARTED_STATUS = ("idle", "open", "new", "todo", "to do", "to-do", "queued", "pending", "not started")


def _loop_tasks(titles, rows, now, stall_seconds=1200, agents=None, project_dir=None, provider=None, unusable=None):
	"""Pending, stalled and unclosed task ids of the open ledger tasks (a ledger status starting with HELD_STATUS is skipped).
	Pending: progress idle and a ledger status that is empty or says "not started" (NOT_STARTED_STATUS), highest importance
	first; other free texts ("fixed in clone ...") are never pushed as new work. Stalled: progress in_progress and the last sign
	of life older than STALL_SECONDS: the progress row update, or the status file, log or registration time of a running linked
	agent (AGENTS = registry entries, see `_linked_agents`); a task whose linked agents all finished is never stalled (the
	finished-agent nudge covers it), and a task in review waits for the master, not for an agent. Unclosed: progress done or
	failed while the ledger task is still open. A task bound to one provider (`only_provider`) is neither pending nor stalled for a loop
	of another PROVIDER, nor while that provider is in UNUSABLE ({provider: reason}). A corrupt row or ledger entry is skipped, never raised."""
	progress = _rows_by_id(rows)
	agents = agents or []
	project_dir = project_dir or os.getcwd()
	pending, stalled, unclosed = [], [], []
	for tid, meta in titles.items():
		if not isinstance(meta, dict):
			continue
		status = str(meta.get("ledger_status") or "").strip().lower()
		if not meta.get("open") or status.startswith(HELD_STATUS):
			continue
		row = progress.get(tid, {})
		state = row.get("state", "idle")
		only = meta.get("only_provider")
		if only and (only != provider or only in (unusable or {})) and state in ("idle", "in_progress"):
			continue
		if state == "idle" and (not status or status.startswith(NOT_STARTED_STATUS)):
			pending.append((-importance_rank(row.get("importance")), tid))
		elif state in TERMINAL_STATES:
			unclosed.append(tid)
		elif state == "in_progress":
			linked = _linked_agents(tid, row, meta, agents)
			alive = [e for e in linked if _agent_running(e, project_dir)]
			if linked and not alive:
				continue
			last = [_num(row.get("updated_at"), now)] + [_agent_activity(e, project_dir) for e in alive]
			if now - max(t for t in last if t is not None) >= stall_seconds:
				stalled.append(tid)
	return {"pending": [tid for _, tid in sorted(pending)], "stalled": sorted(stalled), "unclosed": sorted(unclosed)}


def _agents_done_tasks(titles, rows, agents, project_dir):
	"""Ids of the open ledger tasks whose linked agents (see `_linked_agents`) all finished: at least one linked agent, none
	running, handed off or orphaned (an orphaned agent's task returns to pending instead). Skipped: held ledger statuses (HELD_STATUS), a progress state of blocked or review (`t-est N --state blocked|review`
	silences the reminder for a task kept open on purpose), and done or failed (the "unclosed" line covers those)."""
	progress = _rows_by_id(rows)
	out = []
	for tid, meta in titles.items():
		if not isinstance(meta, dict):
			continue
		status = str(meta.get("ledger_status") or "").strip().lower()
		if not meta.get("open") or status.startswith(HELD_STATUS):
			continue
		row = progress.get(tid, {})
		if row.get("state", "idle") not in ("idle", "in_progress"):
			continue
		linked = _linked_agents(tid, row, meta, agents)
		if linked and not any(_agent_running(e, project_dir) or e.get("orphaned") or _agent_handoff(e, project_dir) for e in linked):
			out.append(tid)
	return sorted(out)


def _close_lines(task_ids, agents, titles, rows, project_dir):
	"""One reminder line per task in TASK_IDS: all its linked agents are done, so close it or start the next step."""
	progress = _rows_by_id(rows)
	lines = []
	for tid in task_ids:
		names = []
		for e in _linked_agents(tid, progress.get(tid, {}), titles.get(tid), agents):
			name = e.get("agent") or e.get("agent_id")
			if name and name not in names:
				names.append(str(name))
		lines.append("task loop: T%d: all agents done (%s) -> close it: t-done %d / t-prerelease %d, or start the next step "
		             "(t-est %d --state blocked|review silences this)" % (tid, ", ".join(names[:6]), tid, tid, tid))
	return lines


PAUSE_KEYS = ("pid", "lstart", "fence_token")
PAUSE_FILE = "task-loop-pause.json"	# `task-loop stop` marker or a session pause (`task-loop-check --pause`)
NOTIFIED_FILE = "task-loop-notified.json"	# push text -> last push time (dedup of inbox posts, prompt and stop lines)
WANTED_FILE = "task-loop-wanted.json"	# fence whose loop should run, and when it was last started (self-healing)
STOP_CHAIN_FILE = "task-loop-stop-chain.json"	# lines that blocked the current stop chain


def _pause_state(path, owner):
	"""True = paused: a `task-loop stop` marker ("stopped": true; holds for every session and survives re-claims until
	`task-loop start`) or a session pause (`task-loop-check --pause`) of exactly this OWNER session (pid, start time, fence
	token). False = not paused (no file, or another session's session pause). None = unreadable or corrupt file."""
	try:
		saved = json.loads(Path(path).read_text(encoding="utf-8"))
	except FileNotFoundError:
		return False
	except (OSError, ValueError, UnicodeDecodeError):
		return None
	if isinstance(saved, dict) and saved.get("stopped") is True:
		return True
	if not isinstance(saved, dict) or set(saved) != set(PAUSE_KEYS):
		return None
	return all(saved[key] == (owner or {}).get(key) for key in PAUSE_KEYS)


def _loop_stopped(path):
	"""True when the pause file at PATH holds a `task-loop stop` marker (the loop must exit and stay off until `task-loop
	start`); a session pause, a missing or a corrupt file gives False."""
	saved = _read_json(path)
	return isinstance(saved, dict) and saved.get("stopped") is True


WAITING_PREFIX = "task loop: waiting "


def _loop_lines(tasks, running=0, max_parallel=0, stall_seconds=1200, finished=(), limit_note=""):
	"""Name startable tasks in priority order, then waiting tasks and reasons, stalls and finished-agent nudges."""
	lines = []
	pending = tasks["pending"]
	free = max(0, max_parallel - running) if max_parallel or limit_note else None
	start = []
	waiting = {}
	claimed = {path: f"held by {owner}" for path, owner in (tasks.get("claims") or {}).items()}
	files = tasks.get("files") or {}
	for tid in pending:
		paths = files.get(tid, ())
		conflicts = [f"{p} {claimed[p]}" for p in paths if p in claimed]
		if conflicts:
			reason = "file conflict on " + ", ".join(conflicts)
		elif free is not None and len(start) >= free:
			reason = limit_note or f"task_loop.max_parallel {max_parallel}"
		else:
			start.append(f"T{tid}")
			claimed.update({p: f"also needed by T{tid}" for p in paths})
			continue
		waiting.setdefault(reason, []).append(f"T{tid}")
	if start:
		slots = "no limit" if free is None else f"{free} free slots"
		lines.append(f"task loop: {len(pending)} pending, {running} agents running, {slots}: start {', '.join(start)} now IN PARALLEL "
		             "(own copy per agent or claim an isolated file set; sequence only real conflicts and name them)")
	for tid, reason in (tasks.get("waiting") or {}).items():
		waiting.setdefault(reason, []).append(f"T{tid}")
	lines.extend(WAITING_PREFIX + ", ".join(ids) + " — " + reason for reason, ids in waiting.items())
	span = "%d min" % (stall_seconds // 60) if stall_seconds % 60 == 0 else "%d s" % stall_seconds
	for tid in tasks["stalled"]:
		lines.append("task loop: task T%d stalled >%s: check with sub-agent (master.py t-progress, status file)" % (tid, span))
	for tid in tasks.get("unclosed") or ():
		lines.append("task loop: task T%d is done or failed in t-progress but still open: t-done it, or t-est --state idle to "
		             "retry" % tid)
	return lines + list(finished)


def _inbox_line(M, owner):
	"""One line about unread master-inbox posts (the master's own posts excluded), else None. The loop and the watchdog write
	into the inbox; without this line the master sees those posts only when it runs `master.py inbox` itself."""
	try:
		posts, cur = M.read_inbox()
		cur = max(0, int(cur or 0))
		spid = getattr(M, "session_pid", None)
		if callable(spid):
			# The owner is verified alive already: one session check for all posts instead of one process lookup per post.
			me = owner.get("pid") if owner.get("name") and owner.get("pid") == spid() else None
			own = lambda e, lock: me is not None and e.get("from") == owner.get("name") and e.get("pid") == me
		else:
			own = getattr(M, "_inbox_own", None)
		unread = [(i, e) for i, e in enumerate(posts[cur:], cur + 1) if isinstance(e, dict) and not (own and own(e, owner))]
	except Exception:
		return None
	if not unread:
		return None
	senders = sorted({str(e.get("from") or "?") for _, e in unread})
	return "inbox: %d unread post(s) #%d-#%d from %s: read them (master.py inbox), act, then master.py ack %d" % (
		len(unread), unread[0][0], unread[-1][0], ", ".join(senders[:4]) + (", ..." if len(senders) > 4 else ""), unread[-1][0])


WARNING_PREFIX = "task loop warning: "
ERROR_PREFIX = "task loop error: "


def _loop_blocking(line):
	"""True when a line offers work that can block the Stop hook."""
	return not line.startswith((WAITING_PREFIX, WARNING_PREFIX, ERROR_PREFIX))


def _short_error(ex):
	"""A one-line description of the exception EX (type and first 160 characters)."""
	text = " ".join(str(ex).split())
	return "%s: %s" % (type(ex).__name__, text[:160]) if text else type(ex).__name__


def _read_progress_rows(path):
	"""Progress rows of the sqlite file at PATH, opened read-only; a missing file gives []."""
	import sqlite3
	from contextlib import closing
	if not os.path.isfile(path):
		return []
	with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
		return _all_rows(conn)


def _loop_file_claims(tasks, titles, master, running):
	"""Attach shared file sets, registered agents' file claims and live locks."""
	tasks["waiting"] = {}
	files = {tid: titles[tid]["files"] for tid in tasks["pending"] if titles[tid].get("files")}
	if files:
		normalize = getattr(master, "_norm_lock_path", os.path.normpath)
		tasks["files"] = {tid: list(dict.fromkeys(normalize(p) for p in paths)) for tid, paths in files.items()}
		needed = {p for paths in tasks["files"].values() for p in paths}
		claims = {normalize(p): agent.get("agent") or f"T{tid}" for agent in running for tid in _tasks_of(agent)
		          for p in titles.get(tid, {}).get("files", ())}
		claims.update({p: lock.get("owner") or f"PID {lock.get('pid')}" for p, lock in master.read_file_locks(prune=False).items()
		               if p in needed and master.owner_state({"pid": lock.get("pid")}) != "dead"})
		tasks["claims"] = claims


def _loop_start_limit(master, project_dir):
	"""Return a reason to defer starts using the existing machine-load and optional disk-guard thresholds."""
	load_reason = master.load_limit_reason(master.load_1min()) if hasattr(master, "load_limit_reason") else ""
	if load_reason:
		return load_reason
	guard = sys.modules.get("session_master_plugin_disk_space_guard")
	if hasattr(guard, "agent_start_block"):
		return guard.agent_start_block(project_dir, (master.CONFIG.get("plugins") or {}).get("disk_space_guard"))
	return ""


def _loop_snapshot(api, master, owner, now=None, watchdog=True):
	"""-> (skip reason or None, lines). Observes only: pause file, provider settings, local task state and local quota snapshots.
	Fails open: an unreadable source (pause file, provider settings, progress database, ledger, registry, quota check) gives a
	safe default plus a non-blocking "task loop warning: ..." line, so a broken file is visible and never silences the loop."""
	now = time.time() if now is None else now
	warnings = []
	paused = _pause_state(api.state_path("task-loop-pause.json"), owner)
	if paused is None:
		warnings.append(WARNING_PREFIX + "unreadable pause file task-loop-pause.json ignored (loop kept on): master.py task-loop "
		                "start repairs it, task-loop stop rewrites it")
	elif paused:
		return "paused", []
	try:
		settings = master.P.saved_settings(api.state_dir, master.CONFIG)
		enabled = master.P.context_limits(owner["provider"], master.CONFIG, settings)["task_loop_enabled"]
	except Exception as ex:
		settings, enabled = {}, True
		warnings.append(WARNING_PREFIX + "provider settings unreadable (%s); loop kept on" % _short_error(ex))
	if not enabled:
		return "task loop disabled", []
	rows = []
	try:
		rows = _read_progress_rows(api.state_path("task_progress.db"))
	except Exception as ex:
		warnings.append(WARNING_PREFIX + "progress database unreadable (%s)" % _short_error(ex))
	cfg = _loop_settings(master.CONFIG)
	project_dir = getattr(api, "project_dir", None) or os.getcwd()
	try:
		titles = _load_ledger_titles(project_dir, master)
	except Exception as ex:
		titles = {}
		warnings.append(WARNING_PREFIX + "task ledger unreadable (%s)" % _short_error(ex))
	try:
		quota_ok = _loop_quota(api.state_dir, owner["provider"], master.CONFIG, settings, now)
	except Exception as ex:
		quota_ok = False
		warnings.append(WARNING_PREFIX + "quota check failed (%s); no task pushes until it works" % _short_error(ex))
	agents = _mark_orphans(_agent_entries(os.path.join(api.state_dir, "procs.json")), project_dir,
	                       getattr(master, "proc_alive", None))
	unusable = _unusable_providers(titles, master, api.state_dir, owner["provider"])
	tasks = _loop_tasks(titles, rows, now, cfg["stall_seconds"], agents, project_dir, owner["provider"],
	                    unusable)
	running, finished = _agent_registry(None, project_dir, agents)
	busy = {t for e in agents if e in running or _agent_handoff(e, project_dir) for t in _tasks_of(e)}
	try:
		closing_ids = _agents_done_tasks(titles, rows, agents, project_dir)
		close_lines = _close_lines(closing_ids, agents, titles, rows, project_dir)
	except Exception as ex:
		closing_ids, close_lines = [], []
		warnings.append(WARNING_PREFIX + "all-agents-done check failed (%s)" % _short_error(ex))
	tasks = dict(tasks, pending=[t for t in tasks["pending"] if t not in busy and t not in closing_ids])
	try:
		_loop_file_claims(tasks, titles, master, running)
	except Exception as ex:
		waiting = [tid for tid in tasks["pending"] if titles[tid].get("files")]
		tasks["pending"] = [tid for tid in tasks["pending"] if tid not in waiting]
		tasks.setdefault("waiting", {}).update({tid: "file claims unreadable (%s)" % _short_error(ex) for tid in waiting})
	if unusable:
		progress = _rows_by_id(rows)
		for tid, meta in titles.items():
			provider = meta.get("only_provider")
			status = meta.get("ledger_status", "").lower()
			if (provider in unusable and meta.get("open") and tid not in busy and tid not in closing_ids
			        and progress.get(tid, {}).get("state", "idle") == "idle"
			        and (not status or status.startswith(NOT_STARTED_STATUS))):
				tasks["waiting"][tid] = f"{provider} — {unusable[provider]}"
	if not quota_ok:
		reason = "quota low or unconfirmed"
		return reason, _loop_lines(dict(tasks, stalled=[], unclosed=[]), max_parallel=0, limit_note=reason) + warnings
	try:	# agents and quiet runs of other projects on this machine
		slots, limit_note = master._submod("machine_runs").agent_slots(cfg["max_parallel"])
	except Exception:
		slots, limit_note = cfg["max_parallel"], ""
	if tasks["pending"]:
		try:
			resource = _loop_start_limit(master, project_dir)
			if resource:
				slots, limit_note = 0, resource
		except Exception as ex:
			warnings.append(WARNING_PREFIX + "machine resource check failed (%s)" % _short_error(ex))
	nudge_titles = {tid: meta for tid, meta in titles.items() if not meta.get("ledger_status", "").lower().startswith("blocked: waits for ")}
	# Handoffs without linked tasks still surface.
	end_lines = (_handoff_lines(agents, nudge_titles, project_dir) + close_lines + _finished_lines(finished, running, nudge_titles, rows)
	             + _orphan_lines(agents, running, nudge_titles))
	lines = _loop_lines(tasks, len(running), slots, cfg["stall_seconds"], end_lines, limit_note)
	if lines and lines[0].startswith("task loop: %d pending," % len(tasks["pending"])) and hasattr(master, "_submod"):
		try:
			pq = master._submod("provider_quota")
			order, quotas = pq.cached_order(api.state_dir, master.CONFIG, settings, owner["provider"], now=now)
			hint = ", ".join("%s (%s)" % (p, pq.quota_label(p, quotas)) for p in order)
			if hint:
				lines[0] += ". Provider order for unbound tasks within capability limits: " + hint
			else:
				lines = _loop_lines(tasks, len(running), 0, cfg["stall_seconds"], end_lines, "no eligible provider with quota remaining")
		except Exception as ex:
			warnings.append(WARNING_PREFIX + "provider ranking failed (%s)" % _short_error(ex))
	try:
		if watchdog:
			lines += [str(l) for l in master.watchdog_lines() or []]	# T80: stalled sub-agents (once per state)
	except Exception:
		pass
	return None, lines + warnings


def register(api):
	"""Register the task-progress commands and hooks with the master plugin API."""
	project_dir =getattr(api, "project_dir", None) or os.getcwd()
	kit_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	master_py = os.path.join(kit_dir, "master.py")

	def _db():
		"""Open the progress database."""
		conn = api.sqlite("task_progress.db")
		_init_db(conn)
		try:	# T83: lazily revert tasks still "in_progress" for an agent that has finished
			reconcile_owners(conn, os.path.join(api.state_dir, "procs.json"), project_dir)
		except Exception:
			pass
		return conn

	def cmd_loop_check(args):
		"""task-loop-check [--pause | --resume]: print the pending and stalled task ids as JSON once, or pause/resume the session."""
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
		session = {key: owner[key] for key in PAUSE_KEYS}

		def paused():
			"""True when paused (this session's pause or a `task-loop stop` marker), False when not, None for a corrupt file."""
			return _pause_state(pause, owner)

		def invalid_pause():
			"""Report an unreadable pause marker and return exit code 1."""
			print("skipped: invalid pause state. Run --pause then --resume to repair.")
			return 1

		if args:
			# Serialize changes with claim() so stale callers cannot overwrite a successor's pause.
			with open(master.GUARD, "a+") as guard:
				master.lock_ex(guard)
				if _loop_owner(master) != owner:
					print("skipped: master changed")
					return 1
				stopped = _loop_stopped(pause)
				if args == ["--pause"]:
					if not stopped:	# a `task-loop stop` marker is stronger than a session pause: keep it
						_write_json(str(pause), session)
					print("task checks paused for this session")
					return 0
				status = paused()
				if status is None:
					return invalid_pause()
				if stopped:
					print("task loop stopped: master.py task-loop start resumes it")
					return 0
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
		agents = _mark_orphans(_agent_entries(os.path.join(api.state_dir, "procs.json")), project_dir,
		                       getattr(master, "proc_alive", None))
		titles = _load_ledger_titles(project_dir, master)
		tasks = _loop_tasks(titles, rows, now, _loop_settings(master.CONFIG)["stall_seconds"], agents, project_dir, provider,
		                    _unusable_providers(titles, master, api.state_dir, provider))
		busy = {t for e in agents if _agent_running(e, project_dir) or _agent_handoff(e, project_dir) for t in _tasks_of(e)}
		tasks["pending"] = [t for t in tasks["pending"] if t not in busy]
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
		"""Return the module that runs master.py."""
		return sys.modules["__main__"]

	def _notify_seen():
		"""The push-time file (text -> epoch seconds); a missing, unreadable or corrupt file gives {}."""
		seen = _read_json(api.state_path(NOTIFIED_FILE))
		return seen if isinstance(seen, dict) else {}

	def _notify_due(text, gap):
		"""True when TEXT was not pushed within the last GAP seconds (a corrupt time counts as never pushed). Read-only."""
		last = _num(_notify_seen().get(text))
		return last is None or not 0 <= time.time() - last < gap

	def _notify_mark(texts):
		"""Record TEXTS as pushed now; entries older than 25 h are dropped. Serialized by a lock file; never raises."""
		texts = list(texts)
		if not texts:
			return
		now = time.time()
		path = api.state_path(NOTIFIED_FILE)
		try:
			sf = _pc().state_files()
			with sf.locked(path, sf.HOOK_WAIT):
				seen = {k: v for k, v in _notify_seen().items() if _num(v) is not None and 0 <= now - _num(v) < 90000}
				for text in texts:
					seen[text] = now
				_write_json(path, seen)
		except Exception:
			pass

	def _notify_ok(text, gap):
		"""True (and recorded) when TEXT was not pushed within the last GAP seconds."""
		if not _notify_due(text, gap):
			return False
		_notify_mark([text])
		return True

	def _post_master(text, expected_fence=None):
		"""Append to the master inbox without election. Return false if EXPECTED_FENCE no longer owns the lock."""
		M = _main()
		entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": "task-loop", "pid": os.getpid(), "text": text}
		try:
			fence = M.current_fence_token()
		except Exception:
			fence = 0
		if isinstance(fence, int) and fence > 0:
			entry["fence"] = fence
		os.makedirs(os.path.dirname(M.INBOX), exist_ok=True)
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			if expected_fence is not None:
				if (M.read_lock() or {}).get("fence_token") != expected_fence:
					return False
				entry["fence"] = expected_fence
			_pc().state_files().append_jsonl(M.INBOX, [entry], ensure_ascii=False)
		return True

	def _finished_due(line):
		"""False for a finished/orphaned-agent nudge ("agent JOB ...") that was already pushed once (kept for 24 h)."""
		return not line.startswith("agent ") or _notify_due("finished:" + line, 86400)

	def _finished_keys(lines):
		"""The "pushed once" keys of the agent nudges among LINES."""
		return ["finished:" + l for l in lines if l.startswith("agent ")]

	def _once_finished(lines):
		"""Drop the agent nudges that were already pushed once; the others are recorded as pushed now."""
		out = [l for l in lines if _finished_due(l)]
		_notify_mark(_finished_keys(out))
		return out

	def _pid_file():
		"""Return the path of the loop pid file."""
		return api.state_path("task-loop.pid.json")

	def _loop_record():
		"""The loop pid record {pid, lstart, fence_token, started, beat, error, skip}, or None when missing or corrupt."""
		rec = _read_json(_pid_file())
		pid = rec.get("pid") if isinstance(rec, dict) else None
		return rec if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None

	def _hang_seconds():
		"""A loop whose heartbeat is older than this many seconds counts as hung."""
		return max(600, 6 * _loop_settings(_main().CONFIG)["interval_seconds"])

	def _loop_state(rec):
		"""State of the loop process of record REC: "alive", "hung" (alive, heartbeat older than `_hang_seconds`), "dead" or
		"unknown" (the process check failed). A record without a start time is trusted only while its heartbeat is fresh, so a
		reused pid never counts as the loop."""
		try:
			state = _main().owner_state({"pid": rec["pid"], "lstart": rec.get("lstart")})
		except Exception:
			return "unknown"
		beat = _num(rec.get("beat"))
		stale = beat is not None and time.time() - beat > _hang_seconds()
		if state != "dead" and not rec.get("lstart") and (beat is None or stale):
			return "dead"
		if state == "alive" and stale:
			return "hung"
		return state if state in ("alive", "dead") else "unknown"

	def _loop_running():
		"""The loop pid record when its process is alive (and not hung), else None."""
		rec = _loop_record()
		return rec if rec and _loop_state(rec) == "alive" else None

	def _current_loop(M, fence):
		"""The loop record when a loop for FENCE runs (alive, or not checkable right now), else None. A loop left from an older
		fence (a re-claim) exits by itself on its next fence check (within 5 s) and releases the lease; the new loop waits for
		that lease."""
		rec = _loop_record()
		return rec if rec and rec.get("fence_token") == fence and _loop_state(rec) in ("alive", "unknown") else None

	def _spawn_loop():
		"""Start the loop as a detached process; the time is noted, so that `task-loop status` can say "starting" until the first heartbeat."""
		try:
			_write_json(api.state_path("task-loop-spawned.json"), {"time": time.time()})
		except OSError:
			pass
		kwargs = _main().detach_kwargs() if hasattr(_main(), "detach_kwargs") else {}
		subprocess.Popen([sys.executable, "-I", master_py, "task-loop", "run"], cwd=project_dir, stdin=subprocess.DEVNULL,
		                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)

	def _kit_signature():
		"""The changed-state of the kit: size and modification time of VERSION and of every *.py under the kit folder."""
		sig = []
		for base, dirs, files in os.walk(kit_dir):
			dirs[:] = [d for d in dirs if d != "__pycache__"]
			for name in files:
				if name == "VERSION" or name.endswith(".py"):
					path = os.path.join(base, name)
					try:
						st = os.stat(path)
					except OSError:
						continue
					sig.append((path, st.st_size, st.st_mtime_ns))
		return sorted(sig)

	def _install_pending():
		"""True while an install replaces the kit files (or was killed before the end): no new process may load them."""
		return getattr(_main(), "install_pending", lambda kit: False)(kit_dir)

	def _want(fence):
		"""Record that a loop for FENCE should run (the prompt hook restarts a missing one); never raises."""
		try:
			_write_json(api.state_path(WANTED_FILE), {"fence_token": fence, "ts": time.time()})
		except Exception:
			pass

	def _waiter_pending(fence):
		"""True when a loop for FENCE was started less than HEAL_GAP_SECONDS ago (it may still wait for the lease)."""
		wanted = _read_json(api.state_path(WANTED_FILE))
		return (isinstance(wanted, dict) and wanted.get("fence_token") == fence
		        and 0 <= time.time() - _num(wanted.get("ts"), 0) < HEAL_GAP_SECONDS)

	def _stop_loop_process(rec):
		"""Terminate the loop process of record REC (only after its pid and start time were matched); never raises."""
		try:
			_main().terminate(rec["pid"])
		except Exception:
			pass

	def _owner_verdict(M, fence):
		"""-> (verdict, lock) for the loop of FENCE: "ok" (the master is alive), "unknown" (lock or process check failed: retry on
		the next tick), "master changed" (another fence), "no master" (lock file gone) or "master dead". Exactly one process check."""
		try:
			lock = M.read_lock()
		except Exception:
			return "unknown", None
		if not lock:
			return "no master", None
		if not isinstance(lock, dict) or lock.get("unreadable"):
			return "unknown", None
		if lock.get("fence_token") != fence:
			return "master changed", None
		try:
			state = M.owner_state(lock)
		except Exception:
			return "unknown", None
		if state == "alive":
			return "ok", lock
		return ("master dead", None) if state in ("dead", "none") else ("unknown", None)

	def _lease_lost(path, tok):
		"""True when the loop lease at PATH no longer carries our token TOK (taken over or removed)."""
		if not isinstance(tok, dict) or not tok.get("token"):
			return False
		saved = _read_json(path)
		if saved is None and os.path.exists(path):
			return False	# being rewritten by the heartbeat: not lost
		return not isinstance(saved, dict) or saved.get("token") != tok["token"]

	def _loop_tick(M, lock, since):
		"""One loop round: revert tasks of finished agents, post due work and log routine notices. SINCE maps each line of
		the previous round to the time it (re)appeared (None in the first round: every line counts as present all along). A
		line already posted since it appeared repeats at most every repeat_seconds (an unchanged state); a new line, or one that
		went away and came back (a changed state), is posted when its last post is older than inbox_gap_seconds. Warning and
		error lines repeat at most every WARN_GAP_SECONDS. Inbox posts are recorded as pushed only after success.
		-> (skip reason, lines, error or None, the new SINCE map)."""
		_reload_config(M)
		cfg = _loop_settings(M.CONFIG)
		now = time.time()
		try:
			conn = _db()
			try:
				conn.close()
			except Exception:
				pass
		except Exception:
			pass
		skip, lines = _loop_snapshot(api, M, lock)
		if cfg["completion_nudges"] and skip not in ("paused", "task loop disabled"):
			try:
				agents = _agent_entries(api.state_path("procs.json"))
				nudges = _completion_nudges(agents, project_dir, M, now, cfg["completion_quiet_seconds"])
				lines = [line for line in lines if not any(line.startswith(f"agent {job} ") for job in nudges)]
				lines.extend(nudges.values())
			except Exception as ex:
				lines.append(WARNING_PREFIX + "agent completion check failed (%s)" % _short_error(ex))
		since = {l: (since.get(l, now) if since is not None else float("-inf")) for l in lines}
		seen = _notify_seen()
		error = None
		for line in lines:
			if line.startswith(WAITING_PREFIX) or not _finished_due(line):
				continue
			last = _num(seen.get(line))
			gap = cfg["repeat_seconds"] if last is not None and last >= since[line] else cfg["inbox_gap_seconds"]
			diagnostic = line.startswith((WARNING_PREFIX, ERROR_PREFIX))
			if diagnostic:
				gap = max(gap, WARN_GAP_SECONDS)
			if not _notify_due(line, gap):
				continue
			if diagnostic:
				api.log(line)
			else:
				try:
					_post_master(line)
				except Exception as ex:
					error = "inbox post failed (%s)" % _short_error(ex)
					continue
			_notify_mark([line] + _finished_keys([line]))
		try:
			sweep = M._submod("work_sweep").loop_step()
			if sweep:
				api.log("task loop: " + sweep)
		except Exception as ex:
			failure = "work sweep failed (%s)" % _short_error(ex)
			api.log("task loop: " + failure)
			error = error or failure
		try:
			upkeep = M._submod("maintenance").loop_step()
			if upkeep:
				api.log("task loop: " + upkeep)
		except Exception as ex:
			failure = "maintenance failed (%s)" % _short_error(ex)
			api.log("task loop: " + failure)
			error = error or failure
		if skip not in ("paused", "task loop disabled"):
			try:
				recurring = (M._submod("recurring_nudges").loop_step(now)	# opt-in task_loop.recurring: one dated task per due entry
				             if isinstance(M.CONFIG.get("task_loop"), dict) and "recurring" in M.CONFIG["task_loop"] else None)
				if recurring:
					api.log("task loop: " + recurring)
			except Exception as ex:
				api.log("task loop: recurring tasks failed (%s)" % _short_error(ex))
			try:
				_nudge_answers(M, lock["fence_token"], now, cfg["unhandled_answer_seconds"])
			except Exception as ex:
				error = error or "answer reminder failed (%s)" % _short_error(ex)
			try:
				M._submod("maintenance").master_model_step(lock, _post_master)
			except Exception as ex:
				failure = "master model check failed (%s)" % _short_error(ex)
				api.log("task loop: " + failure)
				error = error or failure
		return skip, lines, error, since

	def _run_loop(M):
		"""`task-loop run`: the background loop of the current master fence. It holds the loop lease (one loop at a time),
		keeps a pid record with a heartbeat, and exits when the master dies or changes, the loop is stopped, or the lease is
		lost. An unknown master state (a failed process check) only skips the round."""
		try:
			lock = M.read_lock() or {}
		except Exception:
			lock = {}
		if not (lock.get("lstart") and lock.get("fence_token") and lock.get("provider")):
			print("skipped: unverified master")
			return 1
		fence = lock["fence_token"]
		pause = api.state_path(PAUSE_FILE)
		lease_path = api.state_path("task-loop.lease")
		prev_term = None
		kit_sig, kit_pending = _kit_signature(), None
		try:
			# `task-loop stop` and a restart send SIGTERM: exit through the finally blocks, so the lease and the pid record go at
			# once (a killed loop holds the lease until its TTL runs out).
			prev_term = signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
		except (AttributeError, ValueError, OSError):
			pass
		try:
			# A loop of an older fence may still hold the lease while it exits (a killed one: until its TTL runs out).
			with M.lease(lease_path, 30, "task-loop", timeout=75) as tok:
				if _loop_stopped(pause):
					return 0	# stopped while this loop waited for the lease
				rec = {"pid": os.getpid(), "lstart": M.proc_start_time(os.getpid()), "fence_token": fence,
				       "started": time.time(), "beat": time.time(), "error": None, "skip": None}
				_write_json(_pid_file(), rec)
				since = None
				while True:
					verdict, lock = _owner_verdict(M, fence)
					if verdict not in ("ok", "unknown"):
						return 0
					if verdict == "ok":
						if _loop_stopped(pause):
							return 0
						try:
							rec["skip"], _, rec["error"], since = _loop_tick(M, lock, since)
						except Exception as ex:
							rec["error"] = _short_error(ex)
							print("task-loop: %s" % rec["error"], file=sys.stderr)
					# Kit files changed (an install or update): once they stay unchanged for one more tick, start a fresh loop
					# (it waits for this loop's lease) and end this one. Not while an install is pending.
					cur = _kit_signature()
					if cur == kit_sig or _install_pending():
						kit_pending = None
					elif cur == kit_pending:
						if verdict == "ok" and not _loop_stopped(pause):
							try:
								_spawn_loop()
							except OSError as ex:
								rec["error"] = "cannot restart after a kit update (%s)" % _short_error(ex)
								kit_sig, kit_pending = cur, None
							else:
								return 0
					else:
						kit_pending = cur
					rec["beat"] = time.time()
					try:
						_write_json(_pid_file(), rec)
					except Exception:
						pass
					interval = _loop_settings(M.CONFIG)["interval_seconds"]
					step = min(5, interval)
					for _ in range(max(1, int(interval / step))):
						time.sleep(step)
						if _owner_verdict(M, fence)[0] not in ("ok", "unknown") or _loop_stopped(pause) \
								or _lease_lost(lease_path, tok):
							return 0
		except TimeoutError:
			print("task loop already running")
			return 0
		finally:
			rec = _loop_record()
			if rec and rec.get("pid") == os.getpid():
				try:
					os.unlink(_pid_file())
				except OSError:
					pass
			if prev_term is not None:
				try:
					signal.signal(signal.SIGTERM, prev_term)
				except (ValueError, OSError):
					pass

	def _heal_loop(M, owner, skip):
		"""Prompt hook: restart the background loop when it should run for this master fence (started by `task-loop start` or
		a claim) but is missing, dead or hung. Checked at most every HEAL_GAP_SECONDS; -> a notice line or None."""
		if os.environ.get("SESSION_MASTER_NO_TASK_LOOP") or skip == "task loop disabled":
			return None
		fence = owner.get("fence_token")
		wanted = _read_json(api.state_path(WANTED_FILE))
		if not isinstance(wanted, dict) or wanted.get("fence_token") != fence or _waiter_pending(fence):
			return None
		pause = api.state_path(PAUSE_FILE)
		if _loop_stopped(pause) or _pause_state(pause, owner) is True or _install_pending():
			return None
		if not _notify_ok("heal-check", HEAL_GAP_SECONDS):
			return None
		rec = _loop_record()
		state = _loop_state(rec) if rec else "dead"
		if state == "unknown" or (state == "alive" and rec.get("fence_token") == fence):
			return None
		if state == "hung":
			_stop_loop_process(rec)
		_want(fence)
		try:
			_spawn_loop()
		except OSError as ex:
			return ERROR_PREFIX + "cannot restart the background loop (%s)" % _short_error(ex)
		return "task loop: background loop was %s; restarted it" % ("hung" if state == "hung" else "not running")

	def cmd_task_loop(args):
		"""task-loop start|stop|status|run: the optional background loop that pushes the master (inbox) while tasks wait or
		stall. `stop` holds across re-claims (any session) until `start`."""
		M = _main()
		sub = args[0] if args else "status"
		if sub in ("-h", "--help") or sub not in ("start", "stop", "status", "run"):
			print("usage: master.py task-loop start|stop|status  (start needs the verified master; run is internal)", file=sys.stderr)
			return 0 if sub in ("-h", "--help") else 2
		if sub == "run":
			return _run_loop(M)
		pause = api.state_path(PAUSE_FILE)
		try:
			owner = _loop_owner(M)
		except Exception:
			owner = None
		if sub == "status":
			return _loop_status(M, owner, pause)
		if sub == "stop":
			marker = {"stopped": True, "ts": time.time()}
			marker.update({key: (owner or {}).get(key) for key in PAUSE_KEYS})
			try:
				_write_json(pause, marker)
			except OSError as ex:
				print("task loop: cannot write the stop marker (%s)" % _short_error(ex))
				return 1
			rec = _loop_record()
			if rec and _loop_state(rec) in ("alive", "hung"):
				_stop_loop_process(rec)
			print("task loop stopped; it stays stopped (also after re-claims) until master.py task-loop start")
			return 0
		if not owner:
			print("skipped: unverified master")
			return 1
		repaired = False
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			if _loop_owner(M) != owner:
				print("skipped: master changed")
				return 1
			state = _pause_state(pause, owner)
			if state is not False or _loop_stopped(pause):
				try:
					os.unlink(pause)
				except FileNotFoundError:
					pass
				repaired = state is None
			_want(owner["fence_token"])
		if repaired:
			print("task loop: removed an unreadable pause file")
		rec = _loop_record()
		if rec and rec.get("fence_token") == owner["fence_token"] and _loop_state(rec) == "hung":
			_stop_loop_process(rec)
		elif _current_loop(M, owner["fence_token"]):
			print("task loop already running")
			return 0
		try:
			_spawn_loop()
		except OSError as ex:
			print("task loop: cannot start (%s)" % _short_error(ex))
			return 1
		print("task loop started")
		return 0

	def _loop_status(M, owner, pause):
		"""Print loop health, the configured cap and reasons tasks must wait."""
		rec = _loop_record()
		state = _loop_state(rec) if rec else "dead"
		if state in ("alive", "hung", "unknown"):
			beat = _num(rec.get("beat"))
			text = "running pid %d" % rec["pid"] + ("" if state == "alive" else " (%s)" % state)
			if beat is not None:
				text += " (heartbeat %ds ago)" % max(0, int(time.time() - beat))
		else:
			spawned = _read_json(api.state_path("task-loop-spawned.json"))
			when = _num(spawned.get("time")) if isinstance(spawned, dict) else None
			text = "starting (started %ds ago, no heartbeat yet)" % max(0, int(time.time() - when)) if when is not None and 0 <= time.time() - when < 30 and not _loop_stopped(pause) else "not running"
		paused = _pause_state(pause, owner)
		if _loop_stopped(pause):
			text += "; stopped (master.py task-loop start resumes it)"
		elif paused is None:
			text += "; invalid pause file (master.py task-loop start repairs it)"
		elif paused:
			text += "; session paused"
		if rec and rec.get("error"):
			text += "; last error: %s" % rec["error"]
		limit = _loop_settings(M.CONFIG)["max_parallel"]
		text += "; parallel agents: " + (str(limit) if limit else "no limit")
		if owner:
			try:
				skip, lines = _loop_snapshot(api, M, owner, watchdog=False)
			except Exception as ex:
				skip, lines = "check failed (%s)" % _short_error(ex), []
			if skip and skip != "paused":
				text += "; pushes skipped: %s" % skip
		else:
			lines = []
			text += "; no verified master here"
		print("task loop: " + text)
		for line in lines:
			if line.startswith(WAITING_PREFIX):
				print(line)
		return 0

	def on_prompt_loop(prompt, data):
		"""Prompt hook: add the task-loop lines (parallel start, stalled, finished agents), a restart notice for a missing loop and
		the unread-inbox line to the context of every prompt. Warning and error lines repeat at most every WARN_GAP_SECONDS."""
		M = _main()
		try:
			owner = _loop_owner(M)
		except Exception:
			owner = None
		if not owner:
			return None
		try:
			skip, lines = _loop_snapshot(api, M, owner)
		except Exception as ex:
			skip, lines = None, [ERROR_PREFIX + "task check failed (%s)" % _short_error(ex)]
		lines = [l for l in _once_finished(lines)
		         if not l.startswith((WARNING_PREFIX, ERROR_PREFIX)) or _notify_ok("prompt:" + l, WARN_GAP_SECONDS)]
		try:
			heal = _heal_loop(M, owner, skip)
		except Exception:
			heal = None
		inbox = _inbox_line(M, owner)
		return lines + [l for l in (heal, inbox) if l] or None

	def on_stop_loop(data):
		"""Stop hook text: lines that give work to start (startable tasks, stalled tasks, finished agents) and the
		unread-inbox line, each repeated at most every task_loop.stop_gap_seconds. A stop right after a blocked stop
		(stop_hook_active) gets only lines that block for the first time in this stop chain (task-loop-stop-chain.json), so new
		inbox posts still block and repeats end the chain. Empty -> the stop is not blocked."""
		M = _main()
		try:
			owner = _loop_owner(M)
		except Exception:
			owner = None
		if not owner:
			return None
		try:
			lines = _loop_snapshot(api, M, owner)[1]
		except Exception:
			lines = []
		gap = _loop_settings(M.CONFIG)["stop_gap_seconds"]
		cands = [l for l in lines if _loop_blocking(l) and _finished_due(l)]
		inbox = _inbox_line(M, owner)
		if inbox:
			cands.append(inbox)
		active = bool(isinstance(data, dict) and data.get("stop_hook_active"))
		chain_path = api.state_path(STOP_CHAIN_FILE)
		saved = _read_json(chain_path) if active else None
		shown = [l for l in saved.get("lines") or [] if isinstance(l, str)] if isinstance(saved, dict) else []
		out = [l for l in cands if l not in shown and _notify_due("stop:" + l, gap)]
		try:
			if out or not active:
				_write_json(chain_path, {"lines": shown + out, "ts": time.time()})
		except Exception:
			if active:
				return None	# the chain cannot be recorded: never risk an endless block
		_notify_mark(["stop:" + l for l in out] + _finished_keys(out))
		return out or None

	def on_master_claim(payload):
		"""Autostart after claim / handover-start unless stopped, paused, disabled, unverified, already running or already
		starting. An unreadable pause file is removed (it would otherwise keep the loop off without a reason)."""
		if os.environ.get("SESSION_MASTER_NO_TASK_LOOP"):
			return
		M = _main()
		try:
			lock = M.read_lock() or {}
		except Exception:
			return
		fence = lock.get("fence_token")
		if not (lock.get("lstart") and fence and lock.get("provider")) or fence != (payload or {}).get("fence_token"):
			return
		pause = api.state_path(PAUSE_FILE)
		state = _pause_state(pause, lock)
		if state is True:
			return
		if state is None:
			try:
				os.unlink(pause)
			except OSError:
				pass
		if _current_loop(M, fence) or _waiter_pending(fence):
			return
		try:
			settings = M.P.saved_settings(api.state_dir, M.CONFIG)
			if not M.P.context_limits(lock["provider"], M.CONFIG, settings)["task_loop_enabled"]:
				return
		except Exception:
			pass
		_want(fence)
		try:
			_spawn_loop()
		except OSError:
			pass

	def cmd_t_reg(raw_args):
		"""Run `t-reg`: create a task with an estimate and register its progress."""
		usage = (
			'usage: master.py t-reg --title "short title" --est <duration> '
			'[--importance critical|high|medium|low] [--state idle|in_progress|blocked|review] '
			'[--pct 0..100] [--category C] [--source S] [--batch ID] [--only-provider P] [--after DEPENDENCIES] [--by NAME] [--note "..."] "task description"'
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
			only_provider = _pop_opt(args, "--only-provider")
			after = _pop_opt(args, "--after")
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
		if only_provider:
			sub += ["--only-provider", only_provider]
		if after is not None:
			sub += ["--after", after]
		sub += (["--"] if sep else []) + [" ".join(args)]

		proc = subprocess.run(sub, capture_output=True, **_main().PC.text_kwargs())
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
		"""Run `t-est`: update the estimate, progress, importance or state of a task."""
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

		if state_raw is not None and str(state_raw).strip().lower() == "paused":
			sys.stderr.write(f"note: progress state 'paused' is stored as 'blocked'; `master.py t-pause {tid}` pauses the task itself\n")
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
		if view.get("state") != "done" and view.get("est_seconds"):
			try:
				hint = _main()._submod("reporting").estimate_hint_task(tid, view["est_seconds"])
			except Exception:
				hint = None
			if hint:
				print("  " + hint[1])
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
			paused = lambda v: str((titles.get(v["task_id"]) or {}).get("ledger_status", "")).lower().startswith(("paused", "done, pre-release", "blocked: waits for "))
			here = (_main().read_lock() or {}).get("provider") or _main().P.env_provider_hint() or _main().P.DEFAULT_PROVIDER
			unusable = _unusable_providers(titles, _main(), api.state_dir, here)
			other = lambda v: bool((titles.get(v["task_id"]) or {}).get("only_provider")) and (
				titles[v["task_id"]]["only_provider"] != here or titles[v["task_id"]]["only_provider"] in unusable)	# bound to another or an unusable provider
			pending = [v for v in views if v["open"] and v["state"] == "idle" and not paused(v) and not other(v)]
			if not pending:
				pending = [v for v in views if v["open"] and v["state"] not in TERMINAL_STATES and not paused(v) and not other(v)]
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
		"""Create the progress row of a newly added task."""
		tid = payload.get("id")
		if tid is None:
			return
		text = payload.get("text") or ""
		est_sec = None
		m = _INLINE_EST_RE.search(text)
		raw = (m.group(1) or m.group(2) or "").strip() if m else str(payload.get("est") or "").strip()
		if raw:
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
		"""Update the progress row when a task status changes."""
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
		"""Mark the progress row of a finished task done."""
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
		"""Reset the progress row of a reopened task; mark the row done on t-prerelease and idle again on t-resume;
		a pause stops the clock of a running task (its progress stays); t-block makes the row idle, so that the freed task is pending."""
		if payload.get("kind") != "t":
			return
		if payload.get("type") == "reopen":
			upsert_task_progress(_db(), payload["id"], state="idle", reopened=True, note="Reopened")
		elif payload.get("type") == "prerelease":
			upsert_task_progress(_db(), payload["id"], state="done", actor="master", note="DONE, PRE-RELEASE")
		elif payload.get("type") in ("pause", "postrelease"):
			conn = _db()
			if (_get_row(conn, payload["id"]) or {}).get("state") in ACTIVE_STATES:
				upsert_task_progress(conn, payload["id"], state="idle", actor="master", note="Paused")
		elif payload.get("type") == "block":
			conn = _db()
			state = (_get_row(conn, payload["id"]) or {}).get("state") or "idle"
			if state != "idle":
				upsert_task_progress(conn, payload["id"], state="idle", actor="master", reopened=state in TERMINAL_STATES)
		elif payload.get("type") == "resume":
			conn = _db()
			row = _get_row(conn, payload["id"])
			if row is not None and row.get("state") == "done":
				upsert_task_progress(conn, payload["id"], state="idle", reopened=True, note="Resumed")

	def on_agent_add(payload):
		"""Link a newly registered agent to its tasks in the progress table."""
		tasks = payload.get("tasks") or []
		agent = payload.get("agent") or "agent"
		if not tasks:
			return
		conn = _db()
		est_raw = str(payload.get("est") or "").strip()
		try:
			est_sec = parse_duration(est_raw) if est_raw else None
		except ValueError:
			est_sec = None
		missing = []
		for tid in tasks:
			row = _get_row(conn, tid)
			has_est = bool(row and row.get("est_seconds"))
			if row is None or row.get("state") == "idle":
				upsert_task_progress(
					conn,
					tid,
					state="in_progress",
					actor=agent,
					note=f"started by {agent}",
					est_seconds=None if has_est else est_sec,
				)
			elif est_sec and not has_est:
				upsert_task_progress(conn, tid, est_seconds=est_sec, actor=agent, note="estimate set by agent-add --est")
			if not has_est and not est_sec:
				missing.append("T%d" % int(tid))
		if missing:
			print("hint: %s has no estimate; add --est 30m (agent-add) or t-est N --est 30m, else the dashboard shows an estimate from similar tasks" % ", ".join(missing))

	def on_agent_done(payload):
		"""Reconcile the progress rows after an agent finished."""
		_db()	# T83: reconcile (registry already marks the agent done before this event)

	def status_summary():
		"""Return the task progress lines for the status output."""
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
		"""Return the brief line asking agents to keep their task estimate current."""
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
	api.command("task-loop-check", cmd_loop_check, args="[--pause | --resume]", help="check pending tasks and progress stalls (task_loop.stall_seconds) once using local quota")
	api.command("task-loop", cmd_task_loop, args="start | stop | status", help="background loop that pushes the master (inbox) about pending and stalled tasks; stop = off until start (also across re-claims)")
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
