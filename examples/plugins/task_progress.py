"""Task progress bar, status lifecycle, and ETA estimation plugin for session-master-kit.

Features:
- Register tasks with initial time estimates:
    python3 -I session-master-kit/master.py t-reg --title "Title" --est 2h [--state idle|in_progress] [--category code] "Task text"
- Update estimate, remaining time, progress %, and status (master OR sub-agents):
    python3 -I session-master-kit/master.py t-est N[,N] [--est 1h30m | --remaining 25m] [--pct 60] [--state in_progress|idle|blocked|review|done|failed] [--on DEPENDENCIES] [--by NAME] [--note "..."]
- Inspect progress bars & ETAs in CLI or JSON:
    python3 -I session-master-kit/master.py t-progress [--all] [--json] [--history N]
- Auto-hooks: t_add (initializes idle row + parses inline [est: ...]), t_done (marks done 100%),
  agent_add (auto-starts idle linked tasks -> in_progress), task-loop reconciliation (agent finished -> review or hold), brief_pitfalls (instructs sub-agents on t-est).
"""

from datetime import datetime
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
requires = ">=11.0"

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
	if abs(seconds) < 60:
		txt = _pc().format_seconds(abs(seconds))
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


def _read_progress_rows():
	"""Read one projection of progress from the project ledger."""
	from smk.ledger import progress
	return progress.rows()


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
	until = _num(row.get("snooze_until"), 0)
	return {
		"task_id": int(row["task_id"]),
		"origin": row.get("origin"),
		"state": state,
		"snooze_until": until if state == "in_progress" and until > now else None,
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


def _save_updates(updates, by="master"):
	"""Stage every update before publishing a single revision."""
	from smk.ledger import progress
	def build(state, put):
		"""Stage the batch with a shared timestamp and collect its progress views."""
		views = []
		now = time.time()
		for tid, fields in updates:
			view = _stage(state, put, tid, **dict({"now": now}, **fields))
			if not view:
				return None
			views.append(view)
		return views
	return progress.write(build, by=by)


def _stage(
	snapshot,
	put,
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
	origin=None,
	owner_run=None,
	expected=None,
	correction=None,
	validate=None,
	closed_at=None,
	now=None,
):
	"""Insert or update the progress row of a task and return the new row."""
	now = time.time() if now is None else float(now)
	tid = int(task_id)
	from smk.ledger import progress
	ref = f"T{tid}"
	cur_row = progress.row(snapshot.values, tid)
	task = put.get(ref, snapshot.values.get(ref))
	if not task or (expected is not None and cur_row != expected) or (validate and not validate()):
		return None
	if correction and correction[0] != "ledger-closed" and not cur_row.get("revision"):
		return None
	prev_state = cur_row["state"] if cur_row else "idle"
	if state is None and cur_row:
		origin, owner_run = cur_row.get("origin"), cur_row.get("owner_run")
		if note is not None and origin == "pause":
			origin = "manual"
	else:
		origin = origin or "manual"
	new_state = normalize_state(state) if state is not None else prev_state
	prev_imp = task.get("importance") or "medium"
	new_imp = normalize_importance(importance) if importance is not None else prev_imp

	acc = float((cur_row or {}).get("accumulated_seconds") or 0)
	started_at = (cur_row or {}).get("started_at")
	completed_at = (cur_row or {}).get("completed_at")
	progress_is_explicit = bool(cur_row.get("progress_is_explicit")) if cur_row else False
	if progress_pct is not None:
		progress_is_explicit = True

	# Account for elapsed time up to `now` when active
	stop_at = min(now, closed_at) if closed_at is not None else now
	if prev_state in TIMED_STATES and started_at is not None:
		acc += max(0.0, stop_at - float(started_at))
		started_at = now

	if new_state in TIMED_STATES:
		if started_at is None:
			started_at = now
		completed_at = None
	elif new_state in TERMINAL_STATES:
		started_at = None
		completed_at = stop_at
	else:
		# Idle, blocked and review pause the work clock.
		started_at = None
		completed_at = None

	prev_est = (cur_row or {}).get("est_seconds")
	prev_init_est = (cur_row or {}).get("initial_est_seconds")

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
		new_pct = cur_row.get("progress_pct")
	else:
		new_pct = 0 if new_state == "idle" else None

	new_note = note if note is not None else (cur_row or {}).get("note", "")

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

	if new_imp != prev_imp or "importance" not in task:
		put[ref] = dict(task, importance=new_imp)
	snooze = (cur_row or {}).get("snooze_until") if new_state == prev_state and not reopened else None
	value = dict(state=new_state, progress_pct=new_pct, progress_is_explicit=int(progress_is_explicit),
	             est_seconds=new_est, initial_est_seconds=new_init_est, remaining_seconds=rem_for_hist,
	             accumulated_seconds=acc, started_at=started_at, completed_at=completed_at, eta_epoch=eta_epoch,
	             updated_at=now, updated_by=str(actor or "master"), note=str(new_note or ""), origin=origin,
	             owner_run=owner_run, revision=snapshot.n + 1, snooze_until=snooze,
	             ever_started=bool((cur_row or {}).get("ever_started") or new_state != "idle" or new_pct or acc))
	put[ref + "/progress"] = value
	if correction:
		rule, project, fence = correction
		put[f"{ref}/correction/{snapshot.n + 1}"] = dict(rule=rule, project_id=project, fence=fence,
		                                                owner_run=cur_row.get("owner_run"), previous=prev_state, state=new_state)
	return compute_view(dict(value, task_id=tid, importance=new_imp), now=now)


def _truncate_note(text):
	"""Truncate a status cleanly on a word boundary."""
	limit = 160
	s = " ".join(str(text or "").split())
	if len(s) <= limit:
		return s
	cut = s[:limit].rsplit(" ", 1)[0]
	return (cut if len(cut) >= limit // 2 else s[:limit]).rstrip(" ,;:-") + "…"


def _transition(change, old):
	"""Return progress changes caused by one validated task operation."""
	action = change["event"]
	text = change.get("text") or ""
	state = old.get("state", "idle")
	if action == "add":
		initial = dict(state="idle", is_registration=True, note="")
		match = _INLINE_EST_RE.search(text)
		raw = (match[1] or match[2] or "").strip() if match else change.get("_est")
		if raw:
			try:
				initial["est_seconds"] = parse_duration(raw)
			except ValueError:
				pass
		match = _INLINE_IMP_RE.search(text)
		if match and "importance" not in change:
			try:
				initial["importance"] = normalize_importance(match[1] or match[2])
			except ValueError:
				pass
		return initial
	if action == "status":
		low = text.strip().lower()
		state = None
		if low.startswith(("doing", "working", "in_progress", "in progress", "started", "active")):
			state = "in_progress"
		elif low.startswith(("blocked", "waiting", "hold", "paused")):
			state = "blocked"
		elif low.startswith(("review", "verifying", "testing")):
			state = "review"
		return dict(state=state, note=_truncate_note(text), origin="pause" if low.startswith("paused") else "status")
	if action == "done":
		return dict(state="done", note=_truncate_note(text or change.get("result")))
	if action == "prerelease":
		return dict(state="done", note="DONE, PRE-RELEASE")
	if action == "reopen":
		return dict(state="idle", reopened=True, note="Reopened")
	if action in ("pause", "postrelease") and state in ACTIVE_STATES:
		return dict(state="idle", note="Paused", origin="pause")
	if action == "block" and state not in ("idle", "blocked"):
		return dict(state="idle", reopened=state in TERMINAL_STATES)
	if action == "resume":
		if old.get("origin") == "pause":
			return dict(state="idle", note="", origin="resume")
		if state == "done":
			return dict(state="idle", reopened=True, note="Resumed")
	return {}


def ledger_changes(state, changes, put):
	"""Stage progress with its task command, before publication and notifications."""
	from smk.base.errors import KitError
	now = time.time()
	for change in changes:
		if change.get("kind") != "t" or change.get("imported"):
			continue
		tid = change["id"]
		old = state.values.get(f"T{tid}/progress", {})
		fields = _transition(change, old)
		fields.update(change.get("_progress") or {})
		if "importance" in change:
			fields["importance"] = change["importance"]
		if fields and not _stage(state, put, tid, now=now, **fields):
			raise KitError(f"Cannot update progress for T{tid}")


def _correction(plan, row, project, fence):
	"""Keep private worker reports and diagnostic paths out of project progress."""
	rule, state, actor, note = plan
	if rule.startswith("worker-"):
		note = {"worker-clean": REVIEW_PREFIX + actor + " finished", "worker-hold": actor + " reported a hold",
		        "worker-exit": actor + " exited", "worker-finished": actor + " finished"}[rule]
	return dict(state=state, actor=actor, note=note, expected=row, origin="loop", correction=(rule, project, fence))


def run_changes(state, entry, put, ended=True, entries=None):
	"""Stage estimates, starts and observed exits in the revision of the owning run."""
	from smk.ledger import host, progress
	run = entry.get("run_id")
	if not run or not entry.get("agent") or not _tasks_of(entry):
		return
	if ended and not any((progress.row(state.values, tid) or {}).get("owner_run") == run for tid in _tasks_of(entry)):
		return	# an exit changes only progress that this run still owns
	master = host.submod("ledger").M
	titles = _load_ledger_titles(master.REPO, master)
	agents = [e for e in (entries or []) if e.get("kind") == "agent" and e.get("run_id") != run] + [entry]
	project = entry.get("project_id", "home")
	try:
		est = parse_duration(entry["est"]) if entry.get("est") else None
	except ValueError:
		est = None
	now = time.time()
	for tid in _tasks_of(entry):
		meta = titles.get(tid, {})
		if (not meta or _ledger_closed(meta) or meta.get("project_id", "home") != project
		        or meta["ledger_status"].lower().startswith(HELD_STATUS)):
			continue
		row = progress.row(state.values, tid)
		if ended:
			if not row or row.get("owner_run") != run:
				continue
			plan = _repair(row, agents, master.REPO, meta)
			if plan:
				fields = _correction(plan, row, project, master.current_fence_token())
				_stage(state, put, tid, now=now, **fields)
		else:
			fields = {"est_seconds": est} if est and not (row or {}).get("est_seconds") else {}
			if (_facts(entry, master.REPO, master)["active"] and
			        (not row or row["state"] == "idle" or row.get("origin") == "loop" and row["state"] != "blocked"
			         or row.get("origin") == "agent" and row.get("owner_run") != run)):
				fields.update(state="in_progress", origin="agent", owner_run=run, note=f"started by {entry['agent']}")
			if fields:
				_stage(state, put, tid, now=now, actor=entry["agent"], **fields)


def _worker(entries, actor, numbers, titles):
	"""Authorize by the registered live worker process and assignment. A name alone grants nothing."""
	from smk.session import processes
	entries = [e for e in entries if e.get("worker_pid")]
	if not entries:
		return None
	pid = os.getppid()
	for _ in range(30):
		if not pid or pid <= 1:
			break
		matches = [e for e in entries if e.get("worker_pid") == pid and e.get("worker_lstart")
		           and processes.identity_state(pid, e["worker_lstart"]) == "alive"]
		if matches:
			entry = matches[0]
			if (len(matches) == 1 and not entry.get("ended") and not entry.get("done") and not entry.get("archived")
			        and not entry.get("worker_exit") and entry.get("run_id") and entry.get("agent") == actor
			        and all(n in _tasks_of(entry) and titles.get(n, {}).get("project_id", "home") == entry.get("project_id", "home")
			                for n in numbers)):
				return entry
			return False
		info = processes.ps(pid)
		pid = info[0] if info else None
	return None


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
	"""Epoch seconds of a registry or inbox timestamp (number, local time or ISO with offset), else None."""
	if isinstance(raw, (int, float)) and not isinstance(raw, bool):
		return _num(raw)
	try:
		return datetime.fromisoformat(str(raw)).timestamp()
	except (ValueError, OverflowError, OSError):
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


def _status_files(project_dir):
	"""The kit's module for the status files of all projects when it serves PROJECT_DIR in this process, else None."""
	home = sys.modules.get("smk.session.home")
	if home is None or home.REPO != project_dir and os.path.realpath(home.REPO) != os.path.realpath(project_dir):
		return None
	from smk.agents import status_files
	return status_files


def _status_path(entry, project_dir):
	"""Absolute path of the status file of the registry ENTRY as status-all finds it, None when it names none."""
	path = entry.get("status")
	if not isinstance(path, str) or not path.strip():
		return None
	kit = _status_files(project_dir)
	return kit.status_abspath(entry) if kit else os.path.join(project_dir, path)


class _Observed(dict):
	"""A per-read projection. Registry JSON cannot supply the observation attribute."""


def _facts(entry, project_dir, master=None, now=None):
	"""Use the kit resolver even when the plugin is loaded directly by a test."""
	if isinstance(entry, _Observed):
		return entry.facts
	_pc()
	from smk.agents.state import resolve
	return resolve(entry, project_dir, getattr(master, "STATE", None), now=now, probe=getattr(master, "owner_state", None),
	               locate=lambda e: _status_path(e, project_dir))


def _listings():
	"""Within this block the kit lists each folder once: for a pass over all agents of the registry that only reads."""
	_pc()
	from smk.base import once
	return once.reads(files=True)


def _observe(agents, project_dir, master, now=None):
	"""Sample each worker once. Leave the source entries untouched."""
	out = []
	with _listings():
		for entry in agents:
			row = _Observed(entry)
			row.facts = _facts(entry, project_dir, master, now)
			out.append(row)
	return out


def _verification_pairs(agents, master, owner, now):
	"""Include native liveness in the verification sample without changing scheduling or completion."""
	from smk.agents import native, state
	matches = {}
	if getattr(master, "PROJECT", None) and any(native.eligible(e, e.facts) for e in agents):
		jobs = native.jobs(master.PROJECT, getattr(master, "PROJECTS", None), master.P, now)
		matches, _ = native.match(agents, owner, jobs, master.P)
	for index, entry in enumerate(agents):
		facts = entry.facts
		observed = matches.get(index, {}).get("state")
		if observed in state.LIVE and native.eligible(entry, facts):
			facts = dict(facts, state=observed, active=True, source="native", reason="", drift=[])
		yield entry, facts


def _agent_final(entry, project_dir):
	"""Only a resolved terminal report can produce a finished-agent reminder."""
	facts = _facts(entry, project_dir)
	if facts["state"] in ("DONE", "FAILED", "PARTIAL"):
		return facts["line"] or None


def _agent_handoff(entry, project_dir):
	"""True while this attempt needs a successor."""
	return _facts(entry, project_dir)["state"] == "HANDOFF"


def _handoff_lines(agents, titles, project_dir, master=None):
	"""Request only the outstanding accounting and continuation steps for each open handoff."""
	def project_key(entry, value):
		"""Only comparable project and run or path identifiers can settle a reminder."""
		project = entry.get("project_id", "home")
		if isinstance(project, str) and project and isinstance(value, str) and value:
			return project, value

	def file_key(entry, value):
		"""(project, live place of the file) that the status path VALUE means for ENTRY; the same place before and after the file is archived."""
		kit = _status_files(project_dir)
		if not isinstance(value, str) or not value.strip():
			return None
		if kit:
			return project_key(dict(entry, project_id=kit.entry_key(entry)), kit._norm_status(dict(entry, status=value, archived=True)))
		return project_key(entry, os.path.normpath(os.path.join(project_dir, value)))

	from smk.agents.state import continued_by_name
	taken = set()
	for successor in agents:
		prior = successor.get("continues")
		if not isinstance(prior, list) or not prior:
			continue
		if _facts(successor, project_dir)["state"] == "FAILED":
			continue
		own = file_key(successor, successor.get("status"))
		for predecessor in prior:
			key = file_key(successor, predecessor)
			if key and key != own:
				taken.add(key)
	names = {e.get("agent") for e in agents}

	recorded = None
	lines = []
	for e in agents:
		job, linked = e.get("agent") or e.get("agent_id"), _tasks_of(e)
		open_ids = [t for t in linked if (titles.get(t) or {}).get("open") and not _ledger_closed(titles[t])]
		if not job or (linked and not open_ids) or not _agent_handoff(e, project_dir):
			continue
		run = project_key(e, e.get("run_id"))
		if run and recorded is None and callable(getattr(master, "agent_runs", None)):
			try:
				recorded = {project_key(r, r.get("run_id")) for r in master.agent_runs()
				            if type(r.get("tokens")) is int and r["tokens"] >= 0}
			except Exception as ex:
				recorded = set()
				lines.append(WARNING_PREFIX + "run usage unreadable (%s)" % _short_error(ex))
		steps = []
		if not run or not recorded or run not in recorded:
			steps.append("agent-done %s --tokens N" % job)
		if file_key(e, e.get("status")) not in taken and not any(
				o.get("project_id", "home") == e.get("project_id", "home") and continued_by_name(e, o, names)
				and _facts(o, project_dir)["state"] != "FAILED" for o in agents):
			steps.append("brief %s --continue" % job)
		if steps:
			note = ", %s open" % ", ".join("T%d" % t for t in open_ids) if open_ids else ""
			lines.append(_Line("%s handed off%s: %s." % (job, note, ", then ".join(steps)), job=job))
	return lines


class _Line(str):
	"""A nudge as shown. `key`: all its facts, for the repeat receipts. `job`: set for a nudge about one agent (pushed once)."""
	def __new__(cls, text, key=None, job=None):
		"""Create the line from its text and keep the key and job on it."""
		line = super().__new__(cls, text)
		line.key, line.job = key or text, job
		return line


def _key(line):
	"""The text that decides whether LINE was pushed before."""
	return getattr(line, "key", line)


def _agent_running(entry, project_dir):
	"""Only a verified worker consumes a running slot."""
	return _facts(entry, project_dir)["active"]


def _orphan_lines(agents, running, titles):
	"""Nudge lines for orphaned agents (session gone before a final STATUS) with a linked open task no running agent works on."""
	busy = {t for e in running for t in _tasks_of(e)}
	lines = []
	for e in agents:
		job = e.get("agent") or e.get("agent_id")
		open_ids = [t for t in _tasks_of(e) if (titles.get(t) or {}).get("open") and t not in busy]
		if (e.get("orphaned") or isinstance(e, _Observed) and e.facts["state"] == "ORPHANED") and not e.get("archived") and job and open_ids:
			lines.append(_Line("%s orphaned, %s open: read its status file, agent-done, restart or t-done."
			                   % (job, ", ".join("T%d" % t for t in open_ids)), job=job))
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
		path = _status_path(entry, project_dir) if key == "status" else entry.get(key)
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
		value = _status_path(entry, project_dir) if key == "status" else entry.get(key)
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


def _clean_worker_report(entry, project_dir):
	"""Return the report of an exited worker with an explicitly empty QUESTIONS field."""
	path = _status_path(entry, project_dir)
	if (not entry.get("worker_exit") or type(entry.get("worker_rc")) is not int or entry["worker_rc"] != 0
	        or entry.get("launcher_pid") or not path):
		return None
	try:
		with open(os.path.join(project_dir, path), "rb") as f:
			size = f.seek(0, os.SEEK_END)
			if f.seek(max(0, size - 65536)):
				f.readline()
			lines = [l.strip() for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
	except (OSError, ValueError):
		return None
	if not lines or lines[-1] != "STATUS: DONE":
		return None
	start = max((i for i, l in enumerate(lines[:-1]) if l.startswith("STATUS:") or l.endswith(" Follow-up started.")), default=-1)
	lines = lines[start + 1:-1]
	fields = []
	for i, line in enumerate(lines):
		m = re.match(r"^\W*(DONE|CHECKS|JUDGEMENT CALLS|RULES|QUESTIONS|COST)\W*:\s*(.*)$", line, re.I)
		if m:
			fields.append((i, m))
	for pos in range(len(fields) - 1, -1, -1):
		i, m = fields[pos]
		if m[1].upper() == "QUESTIONS":
			end = fields[pos + 1][0] if pos + 1 < len(fields) else len(lines)
			if end != i + 1 or m[2].strip(" *\t").lower() not in ("", "none", "none."):
				return None
			report = [lines[j] for j, _ in fields[-6:]] if len(fields) >= 6 else lines[-6:]
			return "\n".join(line[:300] for line in report)
	return None


def _completion_nudges(agents, project_dir, master, now, quiet):
	"""_completion_checks() with one listing of each folder."""
	with _listings():
		return _completion_checks(agents, project_dir, master, now, quiet)


def _completion_checks(agents, project_dir, master, now, quiet):
	"""Suggest checking quiet, unclosed agents with evidence of completion."""
	nudges = {}
	ends_with_report = getattr(master, "_ends_with_report", lambda lines: False)
	for e in agents:
		job = e.get("agent") or e.get("agent_id")
		facts = _facts(e, project_dir, master)
		if not job or facts["active"] or facts["state"] in ("HANDOFF", "BLOCKED", "CANCELLED", "PAUSED", "IDLE", "ARCHIVED") or e.get("done") or e.get("ended") or e.get("orphaned"):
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
		ended = exit_time is not None or (native_end and not e.get("worker_pid")) or facts["state"] == "STOPPED"
		if not ended and facts["state"] == "UNKNOWN" and e.get("worker_pid"):
			continue
		if ended or _completion_text(e, project_dir, ends_with_report):
			nudges[job] = _Line(f"{job} may be done: read its output, agent-done.", job=job)
	return nudges


def current_progress(rows, master, agents=None):
	"""Project a read-only set of rows for CLI and dashboard consumers."""
	if agents is None:
		agents = _agent_entries(os.path.join(master.STATE, "procs.json"))
	return project_progress(rows, _load_ledger_titles(master.REPO, master), agents, master.REPO, master)


def project_progress(rows, titles, agents, project_dir, master):
	"""Resolve run outcomes and measured progress without writing. Explicit holds survive new workers."""
	agents = _observe(agents, project_dir, master)
	result = _rows_by_id(rows)
	for tid, row in list(result.items()):
		meta = titles.get(tid, {})
		status = meta.get("ledger_status", "").lower()
		if _ledger_closed(meta):
			result[tid] = dict(row, state="done", started_at=None)
			continue
		plan = _repair(row, agents, project_dir, meta)
		if plan:
			_, state, actor, note = plan
			start = row.get("started_at")
			elapsed = float(row.get("accumulated_seconds") or 0)
			if start:
				elapsed += max(0, time.time() - start)
			result[tid] = dict(row, state=state, started_at=None, accumulated_seconds=elapsed, updated_by=actor, note=note, origin="loop")
		elif not meta.get("open"):
			continue
		elif status.startswith(("blocked", "waiting", "hold", "on hold", "on_hold")) and not status.startswith("blocked: waits for "):
			result[tid] = dict(row, state="blocked", note=meta["ledger_status"])
		elif row["state"] == "in_progress" and row.get("origin") == "agent" and row.get("owner_run"):
			linked = [e for e in agents if tid in _tasks_of(e)]
			if len(linked) == 1 and linked[0].get("run_id") == row["owner_run"] and not _agent_running(linked[0], project_dir) and not _agent_handoff(linked[0], project_dir):
				result[tid] = dict(row, state="review", started_at=None, note="Worker activity unconfirmed. Check the run.")
		elif row["state"] == "idle" and row.get("origin") != "loop" and status.startswith(("doing", "working", "in_progress", "in progress", "started", "active")):
			result[tid] = dict(row, state="in_progress")
		elif (not row.get("origin") and meta.get("resumed_at") and (row.get("updated_at") or 0) <= meta["resumed_at"]
		      and row["state"] in ("blocked", "idle") and (row.get("note") or "").lower().startswith("paused")):
			result[tid] = dict(row, state="idle", note="")
	for tid, meta in titles.items():
		if not meta.get("open") or tid in result:
			continue
		status = meta.get("ledger_status", "").lower()
		if status.startswith(("doing", "working", "in_progress", "in progress", "started", "active")):
			result[tid] = dict(task_id=tid, state="in_progress", updated_by="ledger")
		elif status.startswith(("blocked", "waiting", "hold", "on hold", "on_hold")):
			result[tid] = dict(task_id=tid, state="blocked", note=meta["ledger_status"], updated_by="ledger", origin="ledger")
	for e in agents:
		if e.get("kind") != "agent" or not _tasks_of(e) or not _agent_running(e, project_dir):
			continue
		for tid in _tasks_of(e):
			meta = titles.get(tid, {})
			if not meta.get("open") or meta.get("project_id", "home") != e.get("project_id", "home"):
				continue
			if meta.get("ledger_status", "").lower().startswith(HELD_STATUS):
				continue
			row = result.get(tid, {"task_id": tid, "state": "idle"})
			if row["state"] == "idle" and not (meta.get("resumed_at") and (_epoch_of(e.get("added")) or 0) < meta["resumed_at"]):
				result[tid] = dict(row, state="in_progress", started_at=_epoch_of(e.get("added")), updated_by=e.get("agent"))
	return list(result.values())


def _repair(row, agents, project_dir, meta):
	"""Plan a change only for a generated pause or a uniquely identified, finished run."""
	if meta.get("open") is False and meta.get("closed_revision") and row["state"] != "done":
		return "ledger-closed", "done", "master", "Closed in ledger"
	if not meta.get("open") or meta.get("workflow") or meta.get("ledger_status", "").lower().startswith(HELD_STATUS):
		return
	if (row.get("origin") == "pause" and meta.get("resumed_at") and row["state"] in ("idle", "blocked")
	        and int(row.get("updated_at") or 0) <= meta["resumed_at"]):
		return "resume", "idle", "master", ""
	run = row.get("owner_run")
	if row["state"] != "in_progress":
		return
	linked = [e for e in agents if not e.get("archived") and row["task_id"] in _tasks_of(e)]
	owners = [e for e in linked if run and e.get("run_id") == run]
	if not run and row.get("origin") != "agent" and len(linked) == 1 and linked[0].get("run_id"):
		owners = linked if (_num(row.get("updated_at")) or 0) <= (_num(linked[0].get("worker_exit")) or 0) else []
	if len(owners) != 1 or any(e.get("project_id", "home") != meta.get("project_id", "home") for e in linked):
		return
	owner = owners[0]
	if not owner.get("agent") or sum(e.get("agent") == owner["agent"] for e in linked) != 1:
		return
	hold = failure = final = None
	reports = []
	for e in linked:
		facts = _facts(e, project_dir)
		if e.get("launcher_pid") or e.get("orphaned") or facts["state"] in ("HANDOFF", "UNKNOWN", "REGISTERED", "ORPHANED") or facts["active"]:
			return
		if e.get("worker_pid") and not e.get("worker_exit"):
			return
		if facts["state"] == "BLOCKED":
			hold = facts["line"]
		elif facts["state"] in ("FAILED", "PARTIAL", "CANCELLED", "STOPPED"):
			failure = facts["reason"] or facts["state"]
		elif facts["state"] != "DONE":
			return
		if e is owner:
			final = facts["line"]
		reports.append(_clean_worker_report(e, project_dir))
	job = owner["agent"]
	if not hold and not failure and all(report is not None for report in reports):
		return "worker-clean", "review", job, REVIEW_PREFIX + job + " finished\n" + "\n".join(reports)
	if not run or row.get("origin") != "agent":
		return
	if hold:
		return "worker-hold", "blocked", job, hold
	if failure:
		return "worker-exit", "review", job, f"{job}: {failure}"
	return "worker-finished", "review", job, f"{job} finished ({final or 'agent-done'}); task still open"


def reconcile_owners(procs_path, project_dir, titles=None, now=None, fence=None, valid=None):
	"""Compare registry evidence twice and commit the correction, history and audit row together."""
	raw = _read_json(procs_path)
	if not isinstance(raw, list) or any(not isinstance(e, dict) or (e.get("kind") == "agent" and "tasks" in e
	        and (not isinstance(e["tasks"], list) or len(_tasks_of(e)) != len(e["tasks"]))) for e in raw):
		return []
	agents = [e for e in raw if e.get("kind") == "agent"]
	changed = []
	updates = []
	for row in _read_progress_rows():
		tid = row["task_id"]
		meta = titles.get(tid, {}) if titles is not None else {"open": True}
		plan = _repair(row, agents, project_dir, meta)
		if not plan:
			continue
		if valid and not valid():
			break
		current = _agent_entries(procs_path)
		if current != agents or _repair(row, current, project_dir, meta) != plan:
			continue
		def unchanged(row=row, meta=meta, plan=plan):
			"""Recheck after acquiring the ledger lock."""
			return (not valid or valid()) and _read_json(procs_path) == raw and _repair(row, agents, project_dir, meta) == plan

		fields = _correction(plan, row, meta.get("project_id", "home"), fence)
		updates.append((tid, dict(fields, now=now, validate=unchanged)))
	if updates and _save_updates(updates):
		changed.extend(tid for tid, _ in updates)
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


_TITLES = (None, None)	# (open blocks, closed blocks, events), the titles made of them: the dashboard asks again and again


def _copy_titles(titles):
	"""A copy whose entries a caller may change."""
	return {tid: dict(meta) for tid, meta in titles.items()}


def _load_ledger_titles(project_dir, master=None, activity=None):
	"""Read task titles and version waits from the project ledger."""
	main = master or sys.modules.get("__main__")
	global _TITLES
	out = {}
	if callable(getattr(main, "t_load", None)):
		events = main.ledger_events(False) if callable(getattr(main, "ledger_events", None)) else []
		if activity is not None and events:
			ledger = main._submod("ledger")
			waits = {}
			_, opened, closed = main.t_load(dependencies=waits)	# the replay of this request's task list
			activity.update(waits=waits, events=events)
		else:
			_, opened, closed = main.t_load()
		if _TITLES[0] == (opened, closed, events):
			out = _copy_titles(_TITLES[1])
			opened, closed, events = (), (), ()
		key = (opened, closed, events)
		for is_open, blocks in ((True, opened), (False, closed)):
			for block in blocks:
				tid = main.t_num(block)
				meta = {"open": is_open, "title": block.splitlines()[0].partition("|")[2].strip(),
				        "ledger_status": main.q_field(block, "Status") or ""}
				if main.q_field(block, "After"):
					meta["after"] = main.q_field(block, "After")
				only = main.q_field(block, "Only provider")
				if only:
					meta["only_provider"] = only.strip().lower()
				for line in block.splitlines():
					if line.startswith(("- Task: Files: ", "  Files: ")):
						meta.setdefault("files", []).extend(p.strip() for p in line.split("Files: ", 1)[1].split(",") if p.strip())
				out[tid] = meta
		if events:
			for revision, event in enumerate(events, 1):
				if event.get("kind") == "t" and event.get("id") in out:
					meta = out[event["id"]]
					meta["project_id"] = event.get("project_id", "home")
					meta["revision"] = revision
					if not meta["open"]:
						meta["closed_revision"] = revision
					if event.get("event") == "resume":
						meta["resumed_at"] = main._submod("ledger")._epoch(event.get("ts"))
					elif event.get("event") in ("done", "prerelease"):
						meta["closed_at"] = main._submod("ledger")._epoch(event.get("ts"))
		if any(key):
			_TITLES = (key, _copy_titles(out))
		try:
			from smk.agents import workflows
			for tid in workflows.live_tasks():
				out.get(tid, {})["workflow"] = True
		except Exception:
			pass
	return out


def _ledger_closed(meta):
	"""A completed task, including one finished and awaiting release."""
	return bool(meta) and (not meta["open"] or meta.get("ledger_status", "").lower().startswith("done, pre-release"))


def _with_ledger_snapshot(project_dir, master, action):
	"""Hold the ledger write lock from the status check through publication."""
	if not callable(getattr(master, "t_load", None)):
		return action(_load_ledger_titles(project_dir, master))
	ledger = master._submod("ledger")
	def checked():
		"""Refuse the write if the ledger has damaged lines, else run the action on the loaded titles."""
		if ledger.ledger_damaged_lines():
			raise ValueError("task ledger has damaged lines; progress write refused")
		return action(_load_ledger_titles(project_dir, master))
	return ledger._with_ledger_lock(checked)


def repair_closed_progress(titles):
	"""Reconcile stored rows with confirmed closures, recording each correction atomically."""
	changed, skipped = [], []
	updates = []
	for row in _read_progress_rows():
		tid = row["task_id"]
		meta = titles.get(tid)
		if not _ledger_closed(meta) or row["state"] == "done":
			continue
		closed_at = meta.get("closed_at")
		if closed_at is None:
			closed_at = row["updated_at"]
		updates.append((tid, dict(state="done", actor="master", note="Reconciled with closed ledger task",
		                          closed_at=closed_at, expected=row, origin="ledger",
		                          correction=("ledger-closed", meta.get("project_id", "home"), None))))
	if updates:
		(changed if _save_updates(updates) else skipped).extend(tid for tid, _ in updates)
	return changed, skipped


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
	if view.get("snooze_until"):
		time_part += " | stalls snoozed until " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(view["snooze_until"]))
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


_KIT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _loop_quota(state, provider, config, settings, now, detail=None):
	"""True when the loop may push work for `provider`. A fresh local snapshot (cache file or quota override) decides when there
	is one. Without one, a provider that has a snapshot source (Provider.QUOTA_CACHE) or `task_loop.require_quota: true`
	(strict mode) gives False; otherwise (no snapshot source, or `require_quota: false`) only local signals (Provider.quota_offline,
	e.g. an active rate-limit marker in the provider's transcripts) block. Never starts a provider CLI or a network probe."""
	path = os.path.join(_KIT_DIR, "provider_quota.py")
	spec = importlib.util.spec_from_file_location("task_loop_quota", path)
	pq = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(pq)
	if pq.login_warning(state, provider):
		if detail is not None:
			detail.update(reason=f"{provider} login required", retry_when="login is restored and quota allows work")
		return False
	prov = pq.P.get_provider(provider)	# None for a provider outside the registry (a plugin provider): generic checks only
	threshold = pq.resolve_thresholds(config, settings)["block_below_pct"]
	snapshot = _loop_quota_snapshot(pq, prov, state, provider, config, threshold, now, detail)
	if snapshot is not None:
		return snapshot
	raw = (config or {}).get("task_loop") if isinstance(config, dict) else None
	require = raw.get("require_quota") if isinstance(raw, dict) else None
	if require is True or (require is not False and prov is not None and prov.QUOTA_CACHE):
		if detail is not None:
			detail.update(reason=f"no fresh quota snapshot for {provider}")
		return False
	try:
		probe = prov.quota_offline(pq, now) if prov is not None else pq._probe_recent_rate_limit_errors(provider, now=now)
	except Exception:
		if detail is not None:
			detail.update(reason=f"{provider} offline quota check failed")
		return False
	pct = probe.get("remaining_pct") if isinstance(probe, dict) else None
	if detail is not None and type(pct) in (int, float) and pct <= threshold:
		detail.update(reason=f"{provider} quota {pct}% at or below {threshold}%")
	return pct is None or (type(pct) in (int, float) and threshold < pct)


def _loop_quota_snapshot(pq, prov, state, provider, config, threshold, now, detail=None):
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
		# A snapshot reset invalidates the sample. It cannot promise the next start.
		if detail is not None:
			if type(pct) not in (int, float) or not 0 <= pct <= 100:
				detail.update(reason=f"{provider} quota unavailable")
			elif pct <= threshold:
				detail.update(reason=f"{provider} quota {pct}% at or below {threshold}%")
		return type(pct) in (int, float) and threshold < pct <= 100
	except (OSError, ValueError, TypeError, KeyError, AttributeError):
		return None


LOOP_DEFAULTS = {"max_parallel": 0, "stop_gap_seconds": 30, "inbox_gap_seconds": 120, "interval_seconds": 30, "stall_seconds": 1200,
                 "repeat_seconds": 1800, "completion_quiet_seconds": 300, "unhandled_answer_seconds": 600, "task_review_seconds": 3600}
WARN_GAP_SECONDS = 1800	# a "task loop warning" / "task loop error" line repeats at most this often
HEAL_GAP_SECONDS = 60	# the prompt hook restarts a missing or hung loop at most this often
SLOW_TICK_SECONDS = 60	# diagnostic only, independent of process recovery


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
	out["task_review_nudges"] = raw.get("task_review_nudges") is not False
	out["keep_awake"] = raw.get("keep_awake") is not False
	return out


def _nudge_rules(config, settings):
	"""Load the same project defaults and saved overrides used by the dashboard."""
	_pc()
	from smk.upkeep import nudges
	return {row["id"]: row for row in nudges.rows(config or {}, settings or {})}


def _loop_hang_seconds(config):
	"""A loop whose heartbeat is older than this many seconds counts as hung."""
	return max(600, 6 * _loop_settings(config)["interval_seconds"])


def _loop_progress(rec, now, config):
	"""Describe a running round independently of the time since the preceding heartbeat."""
	beat = _num(rec.get("beat"))
	if beat is None or not 0 < beat <= now:
		return {}
	tick = _num(rec.get("tick_started"))
	start = _num(rec.get("phase_started"))
	phase = rec.get("phase")
	out = {}
	if (tick and start and beat <= tick <= start <= now and phase in (
	        "owner check", "snapshot", "quota", "agents", "tasks", "verification", "reminders", "inbox",
	        "maintenance", "recurring reminders", "model check", "update check")):
		out.update(phase=phase, phase_age=now - start, tick_age=now - tick)
		if now - tick >= SLOW_TICK_SECONDS:
			out["delay"] = "slow tick (%.0f s), %s for %.0f s" % (now - tick, phase, now - start)
	if "delay" not in out and now - beat >= min(60, _loop_settings(config)["interval_seconds"]) + SLOW_TICK_SECONDS:
		out["delay"] = "heartbeat overdue (%.0f s since last heartbeat)" % (now - beat)
	return out


def loop_observed(state_dir, master, now=None):
	"""Report process evidence, heartbeat age and stop requests separately. A stale heartbeat alone cannot prove a hang."""
	now = time.time() if now is None else now
	directory = os.path.join(state_dir, "plugins", "task_progress")
	limit = _loop_hang_seconds(master.CONFIG)
	out = {"state": "missing", "beat_age": None, "hang_seconds": limit, "late": False}
	out["stop_requested"] = _loop_stopped(os.path.join(directory, PAUSE_FILE))
	rec = _read_json(os.path.join(directory, "task-loop.pid.json"))
	pid = rec.get("pid") if isinstance(rec, dict) else None
	if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
		if out["stop_requested"]:
			out["state"] = "stopped"
		return out
	beat = _num(rec.get("beat"))
	if beat is not None and 0 < beat <= now:
		out["beat_age"] = now - beat
	try:
		alive = master.owner_state({"pid": pid, "lstart": rec.get("lstart")})
	except Exception:
		alive = "unknown"
	if alive == "dead":
		out["state"] = "dead"
	elif alive != "alive" or out["beat_age"] is None:
		out["state"] = "unknown"
	elif out["beat_age"] > limit:
		out["state"] = "stale" if rec.get("lstart") else "unknown"	# a reused PID cannot identify the loop
	else:
		out["state"] = "running"
		out["late"] = out["beat_age"] > _loop_settings(master.CONFIG)["interval_seconds"]
	if out["state"] in ("running", "stale") and not out["stop_requested"]:
		out.update(_loop_progress(rec, now, master.CONFIG))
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
		posts, cursor = M.read_inbox(locked=True)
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


def _wait_history(events):
	"""Index wait revisions, subsequent task actions and closure results in ledger order."""
	revisions, updates, closed, rounds = {}, {}, {}, {}
	for index, ev in enumerate(events):
		kind, n, action = ev.get("kind"), ev.get("id"), ev.get("event")
		if kind not in ("t", "q") or not isinstance(n, int):
			continue
		ref = kind.upper() + str(n)
		if action in ("reopen", "resume", "status") or (action == "reply" and ev.get("ask")):
			if closed.pop(ref, None):
				rounds[ref] = rounds.get(ref, 0) + 1
		if action in ("answer", "superseded", "close", "followup", "prerelease", "done"):
			closed.setdefault(ref, (index, ev))
		if kind != "t":
			continue
		if "on" in ev:
			revisions[n] = revisions.get(n, 0) + 1
			updates.pop(n, None)
		elif action == "dep_done":
			closed[n, ev.get("key")] = (index, ev)
		elif action != "wait_release" and not (action == "wait" and "q" in ev):
			updates[n] = index
	return revisions, updates, closed, rounds


def _question_tasks(ledger, events):
	"""Find tasks with an outstanding question, including explicit links in either direction."""
	threads = ledger.question_threads(events)
	opened = {n for n, thread in threads.items() if thread["turn"] in ("author", "master")}
	return {tid for tid, facts in ledger.task_facts(events).items() if opened.intersection(facts["q"])}


def _dependency_messages(activity, ledger, seen=()):
	"""Yield a persistent key, message and project for each outstanding reminder or satisfied dependency."""
	events = activity.get("events", ())
	revisions, updates, closed, rounds = _wait_history(events)
	questions = None
	for tid, meta in activity["titles"].items():
		if not meta["open"]:
			continue
		row = activity["rows"].get(tid, {})
		state = row.get("state", "idle")
		wait = activity.get("waits", {}).get(tid, {})
		project = meta.get("project_id", "home")
		if not wait.get("on"):
			if (state not in ("blocked", "in_progress") or meta.get("after") or meta.get("workflow")
			        or meta["ledger_status"].lower().startswith(("paused", "done", "closed"))
			        or _linked_agents(tid, row, meta, activity.get("verified_agents", activity["agents"]))):
				continue
			if questions is None:
				questions = _question_tasks(ledger, events) if events else set()
			if tid in questions:
				continue
			if activity.get("pending_native") and _linked_agents(tid, row, meta, activity["pending_native"]):
				# Keep any previous receipt until the next verification sample.
				yield f"hourly:{tid}", None, project, None
				continue
			yield f"hourly:{tid}", f"T{tid} {meta['title'][:40].rstrip()} ({state}): no owner, update or t-block.", project, None
			continue

		prefix = f"T{tid}:{revisions.get(tid, 0)}:"
		ack = updates.get(tid, -1)
		unacknowledged = False
		for ref in wait["on"]:
			if ref in wait["remaining"]:
				continue
			target = (tid, ref.split(" ", 2)[1]) if ref.startswith("author ") else ref
			index, ev = closed.get(target, (None, {}))
			cycle = rounds.get(ref, 0)
			# Ledger order disambiguates same-second writes. Progress updates live outside the ledger.
			when = ledger._epoch(ref[5:] if ref.startswith("date ") else ev.get("ts"))
			if (index is not None and index < ack) or (when is not None and int(row.get("updated_at") or 0) > when):
				yield prefix + ref, "", project, cycle
				continue
			if index is not None or ack < 0 or prefix + ref not in seen:
				unacknowledged = True
			yield prefix + ref, f"T{tid}: {ref} closed, t-resume, t-est or t-done.", project, cycle
		if not wait["remaining"]:
			ready = (unacknowledged and not wait["paused"] and tid not in activity["busy"] and not meta.get("workflow") and state == "idle"
			         and meta.get("only_provider") not in activity["unusable"])
			yield prefix + "ready", f"{START_PREFIX}T{tid}: dependencies closed." if ready else "", project, 0


def _nudge_dependencies(path, activity, ledger, now, post, rules=None):
	"""Record successful posts in the leased tick only. Drop receipts when a wait changes, reopens or ends."""
	seen = _read_json(path)
	seen = seen if isinstance(seen, dict) else {}
	current = {}
	for key, text, project, cycle in _dependency_messages(activity, ledger, seen):
		saved = seen.get(key)
		# [time, unchanged repeats, what they were about]; an older file holds the time alone.
		saved, count, mark = saved if isinstance(saved, list) and len(saved) == 3 else (saved, 0, None)
		last = _num(saved)
		kind = "unowned" if cycle is None else "dependency_ready" if key.endswith(":ready") else "dependency_closed"
		rule = (rules or {}).get(kind, {})
		held = kind == "unowned" and int(key.partition(":")[2]) in activity.get("recent", ())
		if text is None or held or not rule.get("enabled", True):
			if last is not None:
				current[key] = seen[key]
			continue
		wait = rule.get("seconds", 3600)
		if cycle is None:	# the pause doubles with each unchanged repeat, up to 8 h
			tid = int(key.partition(":")[2])
			row, meta = activity["rows"].get(tid, {}), activity["titles"][tid]
			about = [row.get("state"), row.get("updated_at"), meta.get("ledger_status")]
			count = min(int(_num(count, 0)), 30) if mark in (None, about) else 0
			wait = max(wait, min(wait * 2 ** count, 8 * 3600))
		if last is None or (now - last >= wait if cycle is None else cycle > last):
			if text and not post(text, project):
				return
			# A ledger item can reopen and close again between two snapshots.
			if cycle and last is not None:
				seen.pop(key.rsplit(":", 1)[0] + ":ready", None)
			if cycle is None:
				count = count + 1 if last is not None and mark in (None, about) else 0
			last = now if cycle is None else cycle
			seen[key] = last if cycle is not None else [last, count, about]
			_write_json(path, seen)
		current[key] = last if cycle is not None else [last, count, about]
	if current != seen:
		_write_json(path, current)


def _nudge_task_review(path, activity, now, seconds, post, text="Review active tasks, close released ones."):
	"""Deliver a scheduled reminder, requiring actionable work only for the built-in task review."""
	saved = _read_json(path)
	last = _num(saved.get("last")) if isinstance(saved, dict) else None
	if last is not None and 0 <= now - last < seconds:
		return
	if activity is not None:
		for tid, meta in activity.get("titles", {}).items():
			status = meta["ledger_status"].lower()
			if not meta["open"] or status.startswith(("paused", "blocked")):
				continue
			row = activity["rows"].get(tid, {})
			if row.get("state") == "blocked":
				continue
			if (not status.startswith("done, pre-release") and row.get("state") == "in_progress"
			        and _num(row.get("snooze_until"), 0) > now):
				continue
			break
		else:
			return
	if post(text):
		_write_json(path, {"last": now})


def _agent_registry(procs_path, project_dir, agents=None):
	"""-> (running, finished): registered agents (procs.json, kind "agent"; or the given AGENTS entries) that still run, and those
	with a final STATUS line that are not archived. Unreadable registry -> ([], [])."""
	agents = _agent_entries(procs_path) if agents is None else agents
	running, finished = [], []
	for e in agents:
		if e.get("archived"):
			continue
		if _agent_final(e, project_dir) or _facts(e, project_dir)["state"] == "BLOCKED":
			finished.append(e)
		elif _agent_running(e, project_dir):
			running.append(e)
	return running, finished


def _rows_by_id(rows):
	"""Progress rows keyed by task id (rows without an id are skipped)."""
	return {row["task_id"]: row for row in rows or () if isinstance(row, dict) and row.get("task_id") is not None}


def _finished_lines(finished, running, titles, rows):
	"""Nudge finished agents about actionable open tasks with no running agent, excluding prerelease tasks."""
	progress = _rows_by_id(rows)
	busy = {t for e in running for t in _tasks_of(e)}
	lines = []
	for e in finished:
		job = e.get("agent") or e.get("agent_id")
		open_ids = [t for t in _tasks_of(e) if (titles.get(t) or {}).get("open") and not _ledger_closed(titles[t]) and t not in busy
		            and (progress.get(t, {}).get("state", "idle") in ("in_progress", "idle")
		                 or progress.get(t, {}).get("origin") == "ledger"
		                 or progress.get(t, {}).get("origin") == "loop" and progress[t]["state"] in ("review", "blocked")
		                 and not str(progress[t].get("note") or "").startswith(REVIEW_PREFIX))]
		if job and open_ids:
			lines.append(_Line("%s finished, %s open: review, t-done or follow up." % (
				job, ", ".join("T%d" % t for t in open_ids)), job=job))
	return lines


def _linked_agents(tid, row, meta, agents):
	"""Registry entries linked to task TID: the task is in their `tasks`, they wrote its progress ROW (updated_by), or their job
	name (4+ characters) appears in the ledger status or the progress note."""
	owner = str(row.get("updated_by") or "")
	text = "%s\n%s" % ((meta or {}).get("ledger_status") or "", row.get("note") or "")
	out = []
	for e in agents:
		job = e.get("agent")
		raw = e.get("tasks") if isinstance(e, dict) else None
		if isinstance(raw, list) and tid in raw and tid in _tasks_of(e) or _agent_named(e, owner) or (isinstance(job, str) and len(job) >= 4 and job in text):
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
		if meta.get("workflow"):
			continue
		if only and (only != provider or only in (unusable or {})) and state in ("idle", "in_progress"):
			continue
		if state == "idle" and (not status or status.startswith(NOT_STARTED_STATUS)):
			pending.append((-importance_rank(row.get("importance")), tid))
		elif state in TERMINAL_STATES:
			unclosed.append(tid)
		elif state == "in_progress" and _num(row.get("snooze_until"), 0) <= now:
			linked = _linked_agents(tid, row, meta, agents)
			alive = [e for e in linked if _agent_running(e, project_dir)]
			if linked and not any(_facts(e, project_dir)["state"] == "RUNNING" for e in alive):
				continue
			last = [_num(row.get("updated_at"), now)] + [_agent_activity(e, project_dir) for e in alive]
			if now - max(t for t in last if t is not None) >= stall_seconds:
				stalled.append(tid)
	return {"pending": [tid for _, tid in sorted(pending)], "stalled": sorted(stalled), "unclosed": sorted(unclosed)}


def _queued_tasks():
	"""Tasks with an agent job in the start queue: a queued task is not free."""
	try:
		from smk.jobqueue import store
		from smk.session import home
		return {j["task"] for j in store.load()["jobs"] if j["kind"] == "agent" and j["state"] not in store.FINAL and j["state_dir"] == home.STATE}
	except Exception:	# no queue on this computer
		return set()


def _busy_tasks(agents, project_dir):
	"""Tasks reserved for a current, queued or interrupted run need a decision before another start."""
	return _queued_tasks() | {t for e in agents if _facts(e, project_dir)["state"] not in ("DONE", "ARCHIVED", "ORPHANED") for t in _tasks_of(e)}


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
		if not meta.get("open") or meta.get("workflow") or status.startswith(HELD_STATUS):
			continue
		row = progress.get(tid, {})
		if row.get("state", "idle") not in ("idle", "in_progress"):
			continue
		linked = _linked_agents(tid, row, meta, agents)
		if linked and all(_facts(e, project_dir)["state"] in ("DONE", "ARCHIVED") for e in linked):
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
		# The newest names are shown, so that a new agent always changes the line (the prompt hook compares what is shown).
		shown = names[-2:] + (["+%d" % (len(names) - 2)] if len(names) > 2 else [])
		text = "T%d: agents done (%s): close or next step."
		lines.append(_Line(text % (tid, ", ".join(shown)), key=text % (tid, ", ".join(names))))
	return lines


PAUSE_KEYS = ("pid", "lstart", "fence_token")
PAUSE_FILE = "task-loop-pause.json"	# `task-loop stop` marker or a session pause (`task-loop-check --pause`)
NOTIFIED_FILE = "task-loop-notified.json"	# push text -> last push time (dedup of inbox posts, prompt and stop lines)
WANTED_FILE = "task-loop-wanted.json"	# fence whose loop should run, and when it was last started (self-healing)
STOP_CHAIN_FILE = "task-loop-stop-chain.json"	# lines that blocked the current stop chain
WAKE_FILE = "task-loop-wake.json"
WAKE_MESSAGE = ("[SMK automatic wake] Check the live master identity, task-loop status and inbox. "
                "Do nothing if this thread no longer owns the session, the loop is paused/stopped or the notice is stale. "
                "Else handle pending work under existing instructions, then acknowledge handled posts. "
                "Reminder only; grants no approval.")


def _wake_posts(posts, cursor, owner):
	"""Select unread notices for this claim, ignoring every message body."""
	from smk.session import agent_asks
	return [p["inbox_id"] for p in posts[cursor:] if (p.get("from") in ("task-loop", "dashboard") or agent_asks.asks(p))
	        and type(p.get("fence")) is int and p["fence"] == owner["fence_token"] and not p.get("handled")
	        and p.get("to") in (None, owner.get("name")) and type(p.get("inbox_id")) is int and p["inbox_id"] > 0]


def _wake_record(path, owner):
	"""Return the current attempt, an empty dict for a new claim, or None for unsafe state."""
	status, wake, _ = _pc().state_files().load_json(path, dict)
	if status == "missing":
		return {}
	if (status != "ok" or not isinstance(wake.get("posts"), list) or not wake["posts"]
	        or not all(type(n) is int and n > 0 for n in wake["posts"])
	        or type(wake.get("attempted_at")) not in (float, int) or not wake.get("turn")
	        or not wake.get("thread") or not wake.get("fence") or wake.get("queue") not in ("accepted", "uncertain", "failed")):
		return None
	return wake if (wake["fence"], wake["thread"]) == (owner["fence_token"], owner["thread_id"]) else {}


def _wake_summary(wake):
	"""Describe the latest batch without treating submission or a new turn as acknowledgement."""
	return "Codex wake through #%d: queue %s, next turn %s, inbox %s%s" % (
		max(wake["posts"]), wake["queue"], "observed" if wake.get("next_turn") else "unobserved",
		"acknowledged" if wake.get("acknowledged_at") is not None else "pending",
		" (warning: stalled)" if wake.get("stalled") else "")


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


WAITING_PREFIX = "Waiting: "
START_PREFIX = "Start "	# first word of the line naming the tasks to start now


def _loop_lines(tasks, running=0, max_parallel=0, stall_seconds=1200, finished=(), limit_note="", blockers=None, limit=None,
                rules=None, repeats=None):
	"""Name startable tasks in priority order, then waiting tasks and reasons, stalls and finished-agent nudges."""
	lines = []
	def notice(name, line):
		"""Leave observations intact and attach the repeat interval to the actual delivery text."""
		rule = (rules or {}).get(name, {})
		if rule.get("enabled", True):
			lines.append(line)
			if repeats is not None and name in ("ready", "unclosed") and rule.get("seconds"):
				repeats[line] = rule["seconds"]

	pending = tasks["pending"]
	free = max(0, max_parallel - running) if max_parallel or limit_note else None
	start = []
	waiting = {}
	# Capture only the final pass (provider ranking may replace the initial allocation).
	if blockers is not None:
		blockers.clear()
		blockers.update(tasks.get("wait_details", {}))
	claimed = {path: f"held by {owner}" for path, owner in (tasks.get("claims") or {}).items()}
	files = tasks.get("files") or {}
	for tid in pending:
		paths = files.get(tid, ())
		conflicts = [f"{p} {claimed[p]}" for p in paths if p in claimed]
		if conflicts:
			reason = "file conflict on " + ", ".join(conflicts)
			if blockers is not None:
				details = tasks.get("claim_details", {})
				evidence = ", ".join(details[p] for p in paths if p in details)
				blockers[tid] = dict(kind="file", reason=reason + (f" ({evidence})" if evidence else ""),
				                     retry_when="the required files are free")
		elif free is not None and len(start) >= free:
			reason = limit_note or f"task_loop.max_parallel {max_parallel}"
			if blockers is not None:
				blockers[tid] = limit or dict(kind="capacity", reason=reason, retry_when="an agent slot opens")
		else:
			start.append(f"T{tid}")
			claimed.update({p: f"also needed by T{tid}" for p in paths})
			continue
		waiting.setdefault(reason, []).append(f"T{tid}")
	if start:
		notice("ready", f"{START_PREFIX}{', '.join(start)}.")
	for tid, reason in (tasks.get("waiting") or {}).items():
		waiting.setdefault(reason, []).append(f"T{tid}")
	lines.extend(WAITING_PREFIX + ", ".join(ids) + " — " + reason for reason, ids in waiting.items())
	span = "%d min" % (stall_seconds // 60) if stall_seconds % 60 == 0 else _pc().format_seconds(stall_seconds)
	for tid in tasks["stalled"]:
		notice("stalled", "T%d stalled >%s: check its agent." % (tid, span))
	for tid in tasks.get("unclosed") or ():
		notice("unclosed", "T%d done/failed but open: t-done, or t-est --state idle." % tid)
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
		unread = [(e.get("inbox_id", i), e) for i, e in enumerate(posts[cur:], cur + 1) if isinstance(e, dict) and not e.get("handled") and not (own and own(e, owner))]
	except Exception:
		return None
	if not unread:
		return None
	senders = sorted({str(e.get("from") or "?") for _, e in unread})
	ids = "#%d" % unread[0][0] if len(unread) == 1 else "#%d..#%d" % (unread[0][0], unread[-1][0])
	return "inbox: %d unread (%s, %s): master.py inbox, act, then master.py ack %d." % (
		len(unread), ids, ", ".join(senders[:4]) + (", ..." if len(senders) > 4 else ""), unread[-1][0])


LINES_FILE = "task-loop-lines.json"	# the lines of the loop's last round, for the Stop hook


def _inputs_stamp(master, state_dir):
	"""Every file the loop's lines are built from (ledger with progress, agent registry, settings, pause), with its size, time
	and inode: the lines of a round hold only while none of them changes."""
	master._submod("ledger")
	from smk.ledger import places, store
	paths = [places.ledger_path(), *master.config_paths(),
	         *(os.path.join(state_dir, name) for name in ("procs.json", "general-settings.json", PAUSE_FILE))]
	return [list(found) for path in paths for found in store._ledger_files(path)]


def _save_lines(path, owner, took, stamp, lines):
	"""Keep the LINES of a loop round that took TOOK seconds and read the files of STAMP, for OWNER's Stop hook (watchdog lines
	are announced once, by the loop)."""
	rows = [[str(l), _key(l), getattr(l, "job", None)] for l in lines if not l.startswith("WATCHDOG ")]
	_write_json(path, {"pid": owner.get("pid"), "lstart": owner.get("lstart"), "fence_token": owner.get("fence_token"),
	                   "ts": time.time() - took, "took": took, "stamp": stamp, "lines": rows})


def _saved_lines(path, master, owner, state_dir):
	"""The lines saved by the loop when they are OWNER's, at most 2 rounds old and no file they were built from has changed;
	None when the caller has to observe itself."""
	try:
		saved = _read_json(path)
		if any(saved[key] != owner.get(key) for key in ("pid", "lstart", "fence_token")):
			return None
		age, took = time.time() - saved["ts"], saved["took"]
		if not 0 <= age <= 2 * (_loop_settings(master.CONFIG)["interval_seconds"] + took):
			return None
		if saved["stamp"] != _inputs_stamp(master, state_dir):
			return None
		return [_Line(text, key, job) for text, key, job in saved["lines"]]
	except Exception:
		return None


WARNING_PREFIX = "task loop warning: "
ERROR_PREFIX = "task loop error: "
REVIEW_PREFIX = "Auto-review: "


def _loop_blocking(line):
	"""True when a line offers work that can block the Stop hook."""
	return not line.startswith((WAITING_PREFIX, WARNING_PREFIX, ERROR_PREFIX, REVIEW_PREFIX))


def _short_error(ex):
	"""A one-line description of the exception EX (type and first 160 characters)."""
	text = " ".join(str(ex).split())
	return "%s: %s" % (type(ex).__name__, text[:160]) if text else type(ex).__name__


def _loop_file_claims(tasks, titles, master, running, explain=False):
	"""Attach shared file sets, registered agents' file claims and live locks."""
	tasks["waiting"] = {}
	files = {tid: titles[tid]["files"] for tid in tasks["pending"] if titles[tid].get("files")}
	if files:
		normalize = getattr(master, "_norm_lock_path", os.path.normpath)
		tasks["files"] = {tid: list(dict.fromkeys(normalize(p) for p in paths)) for tid, paths in files.items()}
		needed = {p for paths in tasks["files"].values() for p in paths}
		claims = {normalize(p): agent.get("agent") or f"T{tid}" for agent in running for tid in _tasks_of(agent)
		          for p in titles.get(tid, {}).get("files", ())}
		for p, lock in master.read_file_locks(prune=False).items():
			if p not in needed or master.owner_state({"pid": lock.get("pid")}) == "dead":
				continue
			claims[p] = lock.get("owner") or f"PID {lock.get('pid')}"
			# A file claim is distinct from the lease protecting the claims registry.
			if explain and lock.get("owner") and lock.get("pid"):
				tasks.setdefault("claim_details", {})[p] = f"{p}: PID {lock['pid']}" + (f" since {lock['since']}" if lock.get("since") else "")
		tasks["claims"] = claims


def _loop_start_limit(master, project_dir):
	"""Return a reason to defer starts using the machine-load threshold."""
	load_reason = master.load_limit_reason(master.load_1min()) if hasattr(master, "load_limit_reason") else ""
	if load_reason:
		return load_reason
	return ""


def _loop_snapshot(api, master, owner, now=None, watchdog=True, activity=None, repair=None, blockers=None, phase=None):
	"""-> (skip reason or None, lines). Observe local state. Only the leased background tick supplies REPAIR.
	When supplied, ACTIVITY receives the running agents and task activity for the background tick, even at low quota.
	Fails open: an unreadable source (pause file, provider settings, progress ledger, ledger, registry, quota check) gives a
	safe default plus a non-blocking "task loop warning: ..." line, so a broken file is visible and never silences the loop."""
	now = time.time() if now is None else now
	warnings = []
	# CLI and dashboard observations never become hook lines or inbox receipts.
	if blockers is not None:
		blockers.clear()
		_pc()
		from smk.base import task_waits
	paused = _pause_state(api.state_path("task-loop-pause.json"), owner)
	if paused is None:
		warnings.append(WARNING_PREFIX + "unreadable pause file task-loop-pause.json ignored, loop on: master.py task-loop "
		                "start repairs, stop rewrites")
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
		if hasattr(master, "_submod"):
			master._submod("ledger")
		rows = _read_progress_rows()
	except Exception as ex:
		warnings.append(WARNING_PREFIX + "progress ledger unreadable (%s)" % _short_error(ex))
	cfg = _loop_settings(master.CONFIG)
	rules = _nudge_rules(master.CONFIG, settings)
	cfg["stall_seconds"] = rules["stalled"]["seconds"]
	repeats = {}
	if activity is not None:
		activity.update(nudges=rules, repeats=repeats)
	# Dashboard and CLI status report all conditions even when their reminders are disabled.
	if blockers is not None:
		rules = {}
	project_dir = getattr(api, "project_dir", None) or os.getcwd()
	try:
		titles = _load_ledger_titles(project_dir, master, activity)
	except Exception as ex:
		titles = {}
		warnings.append(WARNING_PREFIX + "task ledger unreadable (%s)" % _short_error(ex))
	try:
		if activity is not None:
			activity["stored"] = rows
		if repair and not warnings and rows and titles and repair(titles, rows):
			rows = _read_progress_rows()
	except Exception as ex:
		warnings.append(WARNING_PREFIX + "progress repair deferred (%s)" % _short_error(ex))
	for row in rows:
		tid = row.get("task_id")
		if row.get("state") == "blocked" and not str(row.get("note") or "").strip() and titles.get(tid, {}).get("open") and "note" in row:
			warnings.append(WARNING_PREFIX + f"T{tid} blocked, no reason: t-est {tid} --note REASON")
	if phase:
		phase("quota")
	quota = dict(kind="quota", reason="quota low or unconfirmed", retry_when="the quota check confirms capacity") if blockers is not None else None
	try:
		quota_ok = _loop_quota(api.state_dir, owner["provider"], master.CONFIG, settings, now, quota)
	except Exception as ex:
		quota_ok = False
		if quota is not None:
			quota.update(reason="quota check failed (%s)" % _short_error(ex))
		warnings.append(WARNING_PREFIX + "quota check failed (%s); no task pushes until it works" % _short_error(ex))
	if phase:
		phase("agents")
	observed = getattr(api, "observed_agents", None)	# the dashboard's resolutions of the same snapshot; other callers read afresh
	agents = _observe(observed if isinstance(observed, list) else _agent_entries(os.path.join(api.state_dir, "procs.json")), project_dir, master, now)
	if phase:
		phase("tasks")
	if activity is not None:
		activity["registry"] = agents
	rows = project_progress(rows, titles, agents, project_dir, master)
	reviews = [f"{REVIEW_PREFIX}T{r['task_id']} — {r['note'][len(REVIEW_PREFIX):]}" for r in rows
	           if r.get("state") == "review" and r.get("origin") == "loop" and str(r.get("note") or "").startswith(REVIEW_PREFIX)]
	unusable = _unusable_providers(titles, master, api.state_dir, owner["provider"])
	tasks = _loop_tasks(titles, rows, now, cfg["stall_seconds"], agents, project_dir, owner["provider"],
	                    unusable)
	running, finished = _agent_registry(None, project_dir, agents)
	working = running
	busy = _busy_tasks(agents, project_dir)
	if activity is not None:
		activity["registered"] = {e["agent"] for e in agents if isinstance(e.get("agent"), str)}
		activity["observations"] = [(e.get("agent"), e.facts) for e in agents if not e.get("archived")]
		activity["agents"] = working
		activity.update(titles=titles, rows=_rows_by_id(rows), busy=busy, unusable=unusable)
		progress = _rows_by_id(rows)
		activity["tasks"] = any(
			meta.get("open") and not meta["ledger_status"].lower().startswith(HELD_STATUS)
			and (progress[tid].get("state") == "in_progress" if tid in progress
			     else meta["ledger_status"].lower().startswith(("in progress", "in_progress", "doing", "running")))
			for tid, meta in titles.items())
	try:
		closing_ids = _agents_done_tasks(titles, rows, agents, project_dir)
		close_lines = _close_lines(closing_ids, agents, titles, rows, project_dir)
	except Exception as ex:
		closing_ids, close_lines = [], []
		warnings.append(WARNING_PREFIX + "all-agents-done check failed (%s)" % _short_error(ex))
	tasks = dict(tasks, pending=[t for t in tasks["pending"] if t not in busy and t not in closing_ids])
	try:
		_loop_file_claims(tasks, titles, master, running, blockers is not None)
	except Exception as ex:
		waiting = [tid for tid in tasks["pending"] if titles[tid].get("files")]
		tasks["pending"] = [tid for tid in tasks["pending"] if tid not in waiting]
		tasks.setdefault("waiting", {}).update({tid: "file claims unreadable (%s)" % _short_error(ex) for tid in waiting})
		if blockers is not None:
			for tid in waiting:
				reason = tasks["waiting"][tid]
				if isinstance(getattr(ex, "details", None), dict):
					reason = "file claims locked (" + task_waits.lock_owner(ex.details) + ")"
				tasks.setdefault("wait_details", {})[tid] = dict(kind="file", reason=reason, retry_when="file claims can be checked")
	if unusable or blockers is not None:
		progress = _rows_by_id(rows)
		for tid, meta in titles.items():
			provider = meta.get("only_provider")
			status = meta.get("ledger_status", "").lower()
			if (provider and meta.get("open") and tid not in busy and tid not in closing_ids
			        and progress.get(tid, {}).get("state", "idle") == "idle"
			        and (not status or status.startswith(NOT_STARTED_STATUS))):
				if provider in unusable:
					tasks["waiting"][tid] = f"{provider} — {unusable[provider]}"
					if blockers is not None:
						tasks.setdefault("wait_details", {})[tid] = task_waits.provider(provider, unusable[provider])
				elif blockers is not None and provider != owner["provider"]:
					tasks.setdefault("wait_details", {})[tid] = dict(kind="provider", reason=f"only {provider} can run this task",
					                                               retry_when=f"the task is delegated to {provider} or checked by its loop")
	if not quota_ok:
		reason = "quota low or unconfirmed"
		if watchdog:
			try:
				warnings += [str(l) for l in master.watchdog_lines() or []]
			except Exception:
				pass
		return reason, _loop_lines(dict(tasks, stalled=[], unclosed=[]), max_parallel=0, limit_note=reason,
		                           blockers=blockers, limit=quota) + warnings + reviews
	try:	# agents and quiet runs of other projects on this machine
		slots, limit_note = master._submod("machine_runs").agent_slots(cfg["max_parallel"])
	except Exception:
		slots, limit_note = cfg["max_parallel"], ""
	limit = None
	if blockers is not None and limit_note.startswith("quiet heavy run:"):
		limit = dict(kind="capacity", reason=limit_note, retry_when="the quiet run ends")
	if tasks["pending"]:
		try:
			resource = _loop_start_limit(master, project_dir)
			if resource:
				slots, limit_note = 0, resource
				if blockers is not None:
					limit = dict(kind="resource", reason=resource, retry_when="the load returns within the limit")
		except Exception as ex:
			warnings.append(WARNING_PREFIX + "machine resource check failed (%s)" % _short_error(ex))
	nudge_titles = {tid: meta for tid, meta in titles.items() if not meta.get("ledger_status", "").lower().startswith("blocked: waits for ")}
	# Handoffs without linked tasks still surface.
	end_lines = []
	if rules.get("handoff", {}).get("enabled", True):
		end_lines.extend(_handoff_lines(agents, nudge_titles, project_dir, master))
	if rules.get("all_finished", {}).get("enabled", True):
		end_lines.extend(close_lines)
	if rules.get("finished", {}).get("enabled", True):
		end_lines.extend(_finished_lines(finished, running, nudge_titles, rows))
	if rules.get("orphan", {}).get("enabled", True):
		end_lines.extend(_orphan_lines(agents, running, nudge_titles))
	lines = _loop_lines(tasks, len(working), slots, cfg["stall_seconds"], end_lines, limit_note, blockers, limit, rules, repeats)
	if lines and lines[0].startswith(START_PREFIX + "T") and hasattr(master, "_submod"):
		try:
			pq = master._submod("provider_quota")
			order, _ = pq.cached_order(api.state_dir, master.CONFIG, settings, owner["provider"], now=now)
			hint = ", ".join(order)	# names only: a moving percentage would make the line new on every tick
			if hint:
				seconds = repeats.pop(lines[0], None)
				lines[0] = lines[0][:-1] + " (order " + hint + ")."
				if seconds is not None:
					repeats[lines[0]] = seconds
			else:
				reason = "no eligible provider with quota remaining"
				lines = _loop_lines(tasks, len(working), 0, cfg["stall_seconds"], end_lines, reason, blockers,
				                    dict(kind="quota", reason=reason, retry_when="an eligible provider has quota"), rules, repeats)
		except Exception as ex:
			warnings.append(WARNING_PREFIX + "provider ranking failed (%s)" % _short_error(ex))
	try:
		if watchdog:
			lines += [str(l) for l in master.watchdog_lines() or []]	# T80: stalled sub-agents (once per state)
	except Exception:
		pass
	return None, lines + warnings + reviews


def loop_status_snapshot(api, master, owner, activity=None):
	"""Collect per-task explanations only for interactive readers, alongside the original hints."""
	blockers = {}
	reason, lines = _loop_snapshot(api, master, owner, watchdog=False, blockers=blockers, activity=activity)
	return reason, lines, blockers


def _held_tasks(activity):
	"""Report holds and worker waits from the same observation, without adding push lines."""
	from smk.base import task_waits
	for tid, meta in activity.get("titles", {}).items():
		status = meta["ledger_status"]
		if not meta["open"] or status.lower().startswith(("paused", "done", "closed")):
			continue
		row = activity["rows"].get(tid, {})
		refs = activity.get("waits", {}).get(tid, {}).get("remaining")
		if refs:
			yield tid, task_waits.dependency(tid, refs, status)
		if row.get("state") == "blocked" and not (refs and row.get("origin") == "ledger"):
			yield tid, task_waits.manual(row.get("note"))
	for agent in activity.get("agents", ()):
		wait = agent.facts.get("wait")
		if wait:
			for tid in _tasks_of(agent):
				meta = activity["titles"].get(tid, {})
				if meta.get("open") and meta.get("project_id", "home") == agent.get("project_id", "home"):
					yield tid, task_waits.worker(agent["agent"], wait)


def register(api):
	"""Register the task-progress commands and hooks with the master plugin API."""
	global _KIT_DIR
	project_dir = getattr(api, "project_dir", None) or os.getcwd()
	if isinstance(getattr(api, "kit_dir", None), str):
		_KIT_DIR = api.kit_dir
	kit_dir = _KIT_DIR
	master_py = os.path.join(kit_dir, "master.py")

	def write_progress(numbers, **fields):
		"""Recheck assignment, task state and master ownership under the session and ledger locks."""
		master = _main()
		titles = _load_ledger_titles(project_dir, master)
		def checked(current):
			"""Validate actor and task snapshots, then save progress with run ownership."""
			actor = fields["actor"]
			entries = _agent_entries(os.path.join(api.state_dir, "procs.json"))
			owner = master.master_blocks(master.session_pid(), locked=True)
			worker = _worker(entries, actor, numbers, current)
			if worker is False or (owner and not worker):
				print("Progress requires the master or the assigned live worker.", file=sys.stderr)
				return None
			updates = []
			for n in numbers:
				meta = current.get(n)
				if not meta or _ledger_closed(meta) or meta != titles.get(n):
					return None
				update = dict(fields)
				if update.get("state") == "in_progress":
					matches = [e for e in entries if e.get("agent") == actor and n in _tasks_of(e)
					           and e.get("run_id") and _facts(e, project_dir, master)["active"]]
					if worker or len(matches) == 1:
						update.update(origin="agent", owner_run=(worker or matches[0])["run_id"])
				updates.append((n, update))
			return _save_updates(updates, by="R:" + worker["run_id"] if worker else "master")
		with open(master.GUARD, "a+") as guard:
			master.lock_ex(guard)
			return _with_ledger_snapshot(project_dir, master, checked)

	def cmd_loop_check(args):
		"""task-loop-check [--pause | --resume]: print the pending and stalled task ids as JSON once, or pause/resume the session."""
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
		master._submod("ledger")
		rows = _read_progress_rows()
		now = time.time()
		agents = _observe(_agent_entries(os.path.join(api.state_dir, "procs.json")), project_dir, master, now)
		titles = _load_ledger_titles(project_dir, master)
		rows = project_progress(rows, titles, agents, project_dir, master)
		tasks = _loop_tasks(titles, rows, now, _nudge_rules(master.CONFIG, settings)["stalled"]["seconds"], agents, project_dir, provider,
		                    _unusable_providers(titles, master, api.state_dir, provider))
		busy = _busy_tasks(agents, project_dir) | set(_agents_done_tasks(titles, rows, agents, project_dir))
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

	def _notify_mark(texts, at=None):
		"""Keep receipts, stamped AT (default now), for at least 25 hours and through the longest configured notification interval."""
		texts = list(texts)
		if not texts:
			return
		now = time.time()
		path = api.state_path(NOTIFIED_FILE)
		try:
			sf = _pc().state_files()
			M = _main()
			rules = _nudge_rules(M.CONFIG, M.P.saved_settings(api.state_dir, M.CONFIG))
			retain = max(90000, rules["ready"]["seconds"], rules["unclosed"]["seconds"])
			with sf.locked(path, sf.HOOK_WAIT):
				seen = {k: v for k, v in _notify_seen().items() if _num(v) is not None and 0 <= now - _num(v) < retain}
				for text in texts:
					seen[text] = now if at is None else at
				_write_json(path, seen)
		except Exception:
			pass

	def _notify_ok(text, gap):
		"""True (and recorded) when TEXT was not pushed within the last GAP seconds."""
		if not _notify_due(text, gap):
			return False
		_notify_mark([text])
		return True

	stamps = {}	# record file of a reminder -> its modification time at the first post of this round

	def _recent_tasks(M, agents):
		"""Tasks whose agent was started or ended within the wake window (empty when unknown)."""
		try:
			from smk.session import batching
			return batching.recent_tasks(agents, M.CONFIG)
		except Exception:
			return set()

	def _state_of(line):
		"""The task of a line that only repeats a task's state, else None."""
		try:
			from smk.session import batching
			found = batching.state_task(line)
		except Exception:
			return None
		return found[0] if found else None

	def _post_master(text, expected_fence=None, project_id=None, record=None):
		"""Append to the master inbox without election. Return false if EXPECTED_FENCE no longer owns the lock. RECORD is the file
		that the caller writes after the post: a post of TEXT that the inbox holds for the file as it was before this round's writes
		was made by a loop that was killed before it wrote, and is not made again."""
		M = _main()
		entry = {"ts": datetime.fromtimestamp(time.time()).astimezone().isoformat(timespec="seconds"), "from": "task-loop", "pid": os.getpid(),
		         "text": str(text), "project_id": project_id or "home"}
		if record:
			try:
				stamp = os.stat(record).st_mtime_ns
			except OSError:
				stamp = 0
			name = os.path.basename(record)
			entry["record"] = "%s:%s" % (name, stamp)
			held = (entry["record"], "%s:%s" % (name, stamps.setdefault(record, stamp)))
			if hasattr(M, "read_inbox") and any(p.get("record") in held and p.get("text") == text for p in M.read_inbox()[0]):
				return True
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
			_pc().state_files().append_inbox(M.INBOX, entry)
		return True

	def _finished_due(line):
		"""False for a finished/orphaned-agent nudge ("agent JOB ...") that was already pushed once (kept for 24 h)."""
		return not getattr(line, "job", None) or _notify_due("finished:" + line, 86400)

	def _finished_keys(lines):
		"""The "pushed once" keys of the agent nudges among LINES."""
		return ["finished:" + l for l in lines if getattr(l, "job", None)]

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
		return _loop_hang_seconds(_main().CONFIG)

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

	def _current_loop(M, fence):
		"""The loop record when a loop for FENCE runs (alive, or not checkable right now), else None. A loop left from an older
		fence (a re-claim) exits by itself on its next fence check (within 5 s) and releases the lease; the new loop waits for
		that lease."""
		rec = _loop_record()
		return rec if rec and rec.get("fence_token") == fence and _loop_state(rec) in ("alive", "unknown") else None

	def on_wake_tick(event):
		"""Observe one fenced batch and queue at most one fixed reminder from the live loop."""
		M = _main()
		owner = M.read_lock() or {}
		host = M.P.get_provider(owner.get("provider"))
		if not host or host.MASTER_WAKE != "queue" or owner.get("unreadable"):
			return
		thread, fence = owner.get("thread_id"), owner.get("fence_token")
		if (not isinstance(thread, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread)
		        or type(fence) is not int or fence <= 0 or type(owner.get("pid")) is not int or owner["pid"] <= 0
		        or not owner.get("lstart") or owner["lstart"] == "0"):
			return
		rec = _loop_record()
		if not rec or rec["pid"] != os.getpid() or rec.get("fence_token") != fence or not rec.get("lstart"):
			return
		lease = _read_json(api.state_path("task-loop.lease"))
		if (not isinstance(lease, dict) or not lease.get("token") or lease.get("pid") != rec["pid"]
		        or lease.get("lstart") != rec["lstart"] or M.owner_state(rec) != "alive" or M.owner_state(owner) != "alive"):
			return
		path = api.state_path(WAKE_FILE)
		last = _wake_record(path, owner)
		if last is None:
			return
		now = event["now"]
		posts, cursor = M.read_inbox()
		pending = _wake_posts(posts, cursor, owner)
		if not pending and (not last or (last.get("next_turn") and last.get("acknowledged_at") is not None)):
			return
		provider = M.P.get_provider("gpt")
		found = provider.request_transcript(project_dir, thread)
		turn, idle = provider.transcript_turn(found[0], thread, project_dir) if found else (None, False)
		if last:
			updated = dict(last)
			if turn and turn != last["turn"] and not last.get("next_turn"):
				updated.update(next_turn=turn, observed_at=now)
			if last.get("acknowledged_at") is None:
				archived = _read_json(M.INBOX + ".offset")
				handled = {p["inbox_id"] for i, p in enumerate(posts) if i < cursor or p.get("handled")}
				if all(n in handled or (type(archived) is int and n <= archived) for n in last["posts"]):
					updated["acknowledged_at"] = now
			updated["stalled"] = updated.get("acknowledged_at") is None and now - last["attempted_at"] >= 300
			if updated != last:
				_write_json(path, updated)
				api.log(_wake_summary(updated))
			if (updated.get("acknowledged_at") is None or not pending or max(pending) <= max(last["posts"])
			        or turn == last["turn"] or now - last["attempted_at"] < 120):
				return
		if not idle or _pause_state(api.state_path(PAUSE_FILE), owner) is not False:
			return
		settings = M.P.saved_settings(api.state_dir, M.CONFIG)
		if (not M.P.context_limits("gpt", M.CONFIG, settings)["task_loop_enabled"]
		        or not _loop_quota(api.state_dir, "gpt", M.CONFIG, settings, now)):
			return
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			posts, cursor = M.read_inbox(locked=True)
			pending = _wake_posts(posts, cursor, owner)
			current = _read_json(api.state_path("task-loop.lease"))
			if (not pending or (last and max(pending) <= max(last["posts"])) or _install_pending()
			        or _loop_record() != rec or not isinstance(current, dict) or current.get("token") != lease["token"]
			        or M.read_lock() != owner or M.owner_state(owner) != "alive"
			        or _pause_state(api.state_path(PAUSE_FILE), owner) is not False
			        or provider.transcript_turn(found[0], thread, project_dir) != (turn, True)):
				return
			# Persist uncertainty first. A crash or timeout must never replay this attempt.
			wake = dict(fence=fence, thread=thread, turn=turn, posts=pending, attempted_at=now,
			            queue="uncertain", stalled=False)
			_pc().state_files().write_json(path, wake)
		result = api.run(host.wake_command(thread, WAKE_MESSAGE), timeout=8)
		if result["ok"]:
			wake.update(queue="accepted", receipt_at=time.time())
		elif not result["timed_out"]:
			wake["queue"] = "failed"
		_write_json(path, wake)
		api.log(_wake_summary(wake))

	def _suspended():
		"""Read the installation marker again even inside an existing loop."""
		from smk.base import suspension
		return suspension.active()

	def _spawn_loop():
		"""Start the loop as a detached process; the time is noted, so that `task-loop status` can say "starting" until the first heartbeat."""
		if _suspended() or _loop_stopped(api.state_path(PAUSE_FILE)):
			return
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
			if rec.get("lstart"):  # a fresh heartbeat alone cannot identify a reused PID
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

	def _nudge_unassigned(activity, fence):
		"""Post once per unassigned run, including across loop restarts. Only the lease holder writes this file."""
		path = api.state_path("task-loop-unassigned.json")
		seen = _read_json(path)
		seen = seen if isinstance(seen, dict) else {}
		seen = {job: run for job, run in seen.items() if job in activity["registered"]}
		for e in activity["agents"]:
			job = e.get("agent")
			if not job or _tasks_of(e):
				continue
			run = e.get("run_id") or [e.get("added"), e.get("agent_id")]
			if seen.get(job) != run:
				args = [e.get("owner") or "NAME", job, e.get("what") or "WHAT", e.get("status") or "FILE"]
				command = "master.py agent-add --from %s %s %s --status %s --task N" % tuple(_pc().quote_arg(str(a)) for a in args)
				if not _post_master(f"{job} has no task: {command}", fence, record=path):
					return
				seen[job] = run
				_write_json(path, seen)

	def _loop_tick(M, lock, since, lease, phase):
		"""One loop round: revert tasks of finished agents, post due work and log routine notices. SINCE maps each line of
		the previous round to the time it (re)appeared (None in the first round: every line counts as present all along). A
		line already posted since it appeared repeats at most every repeat_seconds (an unchanged state); a new line, or one that
		went away and came back (a changed state), is posted when its last post is older than inbox_gap_seconds. Warning and
		error lines repeat at most every WARN_GAP_SECONDS. Inbox posts are recorded as pushed only after success.
		-> (skip reason, lines, error or None, the new SINCE map)."""
		if _suspended():
			return "stopped", [], None, since
		phase("snapshot")
		stamps.clear()
		_reload_config(M)
		stamp_path = api.state_path("reconcile.json")
		last = _read_json(stamp_path) or {}
		if not isinstance(last, dict):
			last = {}
		cfg = _loop_settings(M.CONFIG)
		now = time.time()
		due = (last.get("fence") != lock["fence_token"] or not 0 <= now - (_num(last.get("verified_at")) or 0) < 60)
		def repair(titles, rows):
			"""Serialize registry and ledger checks with their writers. Skip ambiguous or stale inputs."""
			procs = os.path.join(api.state_dir, "procs.json")
			fence = lock["fence_token"]

			def valid():
				"""Verify the actual lease, current master, pause and installation gates again."""
				saved = _read_json(api.state_path("task-loop.lease"))
				return (isinstance(saved, dict) and isinstance(lease, dict) and lease.get("token")
				        and saved.get("token") == lease["token"] and not _install_pending()
				        and _pause_state(api.state_path(PAUSE_FILE), lock) is False and _owner_verdict(M, fence)[0] == "ok")

			def needs_repair():
				"""An unlocked negative skips this pass. Recheck positive results under both locks."""
				registry = _read_json(procs)
				if not isinstance(registry, list) or any(not isinstance(e, dict) or
				        (e.get("kind") == "agent" and "tasks" in e and
				         (not isinstance(e["tasks"], list) or len(_tasks_of(e)) != len(e["tasks"]))) for e in registry):
					raise ValueError("incomplete agent registry")
				return any(_repair(row, registry, project_dir, titles.get(row["task_id"], {})) for row in rows)

			if not due or not valid() or not needs_repair():
				return False
			with open(M.GUARD, "a+") as guard:
				M.lock_ex(guard)
				def checked(current_titles):
					"""Revalidate the ledger and lease before reconciling tasks that need repair."""
					if not valid() or M._submod("ledger").ledger_damaged_lines() or titles != current_titles:
						return False
					if not needs_repair():
						return False
					return reconcile_owners(procs, project_dir, titles, now=now, fence=fence, valid=valid)
				return _with_ledger_snapshot(project_dir, M, checked)

		activity = {}
		from contextlib import nullcontext
		began = time.monotonic()
		try:
			stamp = _inputs_stamp(M, api.state_dir)	# taken before the round: a change during it voids its lines
		except Exception:
			stamp = None
		with M.proc_table_snapshot() if hasattr(M, "proc_table_snapshot") else nullcontext():
			skip, lines = _loop_snapshot(api, M, lock, activity=activity, repair=repair, phase=phase)
		try:
			if skip is None and stamp is not None:
				_save_lines(api.state_path(LINES_FILE), lock, time.monotonic() - began, stamp, lines)
			else:	# a skipped round has no lines to give, and older ones no longer hold
				Path(api.state_path(LINES_FILE)).unlink(missing_ok=True)
		except (OSError, TypeError, ValueError):
			pass
		phase("verification")
		rules = activity.get("nudges", {})
		if due and "registry" in activity and not any("unreadable" in line or "repair deferred" in line for line in lines):
			from smk.agents.state import reconcile
			pairs = list(_verification_pairs(activity["registry"], M, lock, now))
			raw = _read_json(os.path.join(api.state_dir, "procs.json"))
			if raw is None and not os.path.exists(os.path.join(api.state_dir, "procs.json")):
				raw = []
			saved = _read_json(api.state_path("task-loop.lease"))
			if (isinstance(raw, list) and all(isinstance(e, dict) for e in raw)
			        and [e for e in raw if e.get("kind") == "agent"] == activity["registry"]
			        and isinstance(saved, dict) and isinstance(lease, dict) and lease.get("token") == saved.get("token") and lease.get("token")
			        and not _install_pending() and _pause_state(api.state_path(PAUSE_FILE), lock) is False
			        and (not hasattr(M, "_submod") or not M._submod("ledger").ledger_damaged_lines())
			        and _owner_verdict(M, lock["fence_token"])[0] == "ok"):
				_write_json(stamp_path, reconcile(pairs, activity["stored"], activity["titles"], now, lock["fence_token"]))
				activity["verified_agents"] = [entry for entry, facts in pairs if facts["active"]]
		phase("reminders")
		if cfg["keep_awake"] and os.environ.get("MASTER_NO_CAFFEINE") != "1" and (activity.get("tasks") or activity.get("agents")):
			try:
				M.caffeine(60, quiet=True)
			except Exception as ex:
				lines.append(WARNING_PREFIX + "keep-awake failed (%s)" % _short_error(ex))
		if activity.get("agents") and rules["unassigned"]["enabled"]:
			try:
				_nudge_unassigned(activity, lock["fence_token"])
			except Exception as ex:
				lines.append(WARNING_PREFIX + "unassigned agent check failed (%s)" % _short_error(ex))
		recent = _recent_tasks(M, activity.get("registry", ()))
		activity["recent"] = recent
		if activity.get("titles") and not skip:
			try:
				if "verified_agents" not in activity:
					from smk.agents import native
					activity["pending_native"] = [e for e in activity["registry"] if native.eligible(e, e.facts)]
				waits = api.state_path("task-loop-dependencies.json")
				def told(text, project):
					"""Post a dependency reminder. One that says "Start T<n>" shares the receipt of the "Start" line of that task."""
					named = re.match(re.escape(START_PREFIX) + r"(T\d+):", text)
					if named:
						repeat = (rules or {}).get("ready", {}).get("seconds") or cfg["repeat_seconds"]
						if not _notify_due("start:" + named[1], repeat):
							return True	# said already
					if not _post_master(text, lock["fence_token"], project, waits):
						return False
					if named:
						_notify_mark(["start:" + named[1]])
					return True
				_nudge_dependencies(waits, activity, M._submod("ledger"), now, told, rules)
			except Exception as ex:
				lines.append(WARNING_PREFIX + "dependency check failed (%s)" % _short_error(ex))
		if rules and rules["completion"]["enabled"]:
			try:
				agents = _agent_entries(os.path.join(api.state_dir, "procs.json"))
				reviews = {tid for tid, row in activity.get("rows", {}).items() if row.get("state") == "review"
				           and row.get("origin") == "loop" and str(row.get("note") or "").startswith(REVIEW_PREFIX)}
				agents = [e for e in agents if not _tasks_of(e) or not reviews.issuperset(_tasks_of(e)) or _clean_worker_report(e, project_dir) is None]
				nudges = _completion_nudges(agents, project_dir, M, now, rules["completion"]["seconds"])
				lines = [line for line in lines if getattr(line, "job", None) not in nudges]
				lines.extend(nudges.values())
			except Exception as ex:
				lines.append(WARNING_PREFIX + "agent completion check failed (%s)" % _short_error(ex))
		try:
			if os.path.exists(os.path.join(api.state_dir, "batches.json")):	# nothing on any batch list: nothing to load
				from smk.upkeep import batch
				lines.extend(batch.loop_lines())
		except Exception as ex:
			lines.append(WARNING_PREFIX + "batch check failed (%s)" % _short_error(ex))
		phase("inbox")
		first = since is None
		since = {l: (since.get(l, now) if since is not None else float("-inf")) for l in lines}
		seen = _notify_seen()
		# A loop killed between a post and its record leaves the post in the inbox: the first round takes the record from there.
		posted = {p.get("text"): _epoch_of(p.get("ts")) for p in M.read_inbox()[0] if p.get("from") == "task-loop"} if first and hasattr(M, "read_inbox") else {}
		# A "Start" line is recorded per task it names, and a later one has other names than the earlier post.
		for text, at in posted.items():
			named = re.match(re.escape(START_PREFIX) + r"T\d+(?:, T\d+)*", text)
			if named and at is not None and at <= now:
				keys = [text] + ["start:" + t for t in re.findall(r"T\d+", named[0])]
				known = _notify_seen()
				_notify_mark([k for k in keys if (_num(known.get(k)) or 0) < at], at)
		error = None
		for line in lines:
			if line.startswith((WAITING_PREFIX, REVIEW_PREFIX)) or not _finished_due(line) or _state_of(line) in recent:
				continue
			last = _num(seen.get(_key(line)))
			repeat = activity.get("repeats", {}).get(line, cfg["repeat_seconds"])
			gap = repeat if last is not None and last >= since[line] else cfg["inbox_gap_seconds"]
			diagnostic = line.startswith((WARNING_PREFIX, ERROR_PREFIX))
			if diagnostic:
				gap = max(gap, WARN_GAP_SECONDS)
			# A "Start" line is due per task it names, also when it was away in between.
			named = re.match(re.escape(START_PREFIX) + r"T\d+(?:, T\d+)*", line)
			started = []
			if named:	# only the tasks that are due are named
				due = [t for t in re.findall(r"T\d+", named[0]) if _notify_due("start:" + t, repeat)]
				if not due:
					continue
				line, started = START_PREFIX + ", ".join(due) + line[named.end():], ["start:" + t for t in due]
			elif not _notify_due(_key(line), gap):
				continue
			at = None
			if diagnostic:
				api.log(line)
			else:
				at = posted.get(line)
				# An agent nudge is pushed once per 24 h; a post from the future (clock set back) does not count.
				if at is None or not 0 <= now - at < (86400 if getattr(line, "job", None) else repeat):
					at = None
					try:
						if not _post_master(line, lock["fence_token"]):
							continue
					except Exception as ex:
						error = "inbox post failed (%s)" % _short_error(ex)
						continue
			_notify_mark([_key(line)] + started + _finished_keys([line]), at)
		phase("maintenance")
		try:
			upkeep = M._submod("maintenance").loop_step()
			if upkeep:
				api.log("task loop: " + upkeep)
		except Exception as ex:
			failure = "maintenance failed (%s)" % _short_error(ex)
			api.log("task loop: " + failure)
			error = error or failure
		if skip not in ("paused", "task loop disabled"):
			phase("daily check")
			try:
				said = M._submod("daily_check").loop_step(now, owner=lock)
				if said:
					api.log("task loop: " + said)
			except Exception as ex:
				api.log("task loop: daily check failed (%s)" % _short_error(ex))
			phase("recurring reminders")
			try:
				recurring = (M._submod("recurring_nudges").loop_step(now, owner=lock)	# opt-in task_loop.recurring: one dated task per due entry
				             if isinstance(M.CONFIG.get("task_loop"), dict) and "recurring" in M.CONFIG["task_loop"] else None)
				if recurring:
					api.log("task loop: " + recurring)
			except Exception as ex:
				api.log("task loop: recurring tasks failed (%s)" % _short_error(ex))
			try:
				if rules["unhandled_answer"]["enabled"]:
					_nudge_answers(M, lock["fence_token"], now, rules["unhandled_answer"]["seconds"])
			except Exception as ex:
				error = error or "answer reminder failed (%s)" % _short_error(ex)
			for key, row in rules.items():
				if row["kind"] != "reminder" or not row["enabled"]:
					continue
				try:
					review = key == "task_review"
					path = api.state_path("task-loop-review.json" if review else f"task-loop-{key}.json")
					_nudge_task_review(path, activity if review else None, now, row["seconds"],
					                   lambda text: _post_master(text, lock["fence_token"], record=path), row["text"])
				except Exception as ex:
					error = error or "%s reminder failed (%s)" % (key, _short_error(ex))
			phase("model check")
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
		if _suspended():
			return 1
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
				if _suspended() or _loop_stopped(pause):
					return 0	# stopped while this loop waited for the lease
				rec = {"pid": os.getpid(), "lstart": M.proc_start_time(os.getpid()), "fence_token": fence,
				       "started": time.time(), "beat": time.time(), "error": None, "skip": None}
				if _suspended():
					return 0
				_write_json(_pid_file(), rec)
				since = None
				marked = None

				def phase(name):
					"""Publish progress between phases. Only the end of a round advances beat."""
					if _suspended():
						raise SystemExit(0)
					nonlocal marked
					now = time.monotonic()
					if marked is not None:
						times[rec["phase"]] = round(now - marked, 3)
					marked = now if name else None
					if name:
						rec.update(phase=name, phase_started=time.time())
					else:
						rec.update(beat=time.time(), last_phase_seconds=times)
						for key in ("tick_started", "phase", "phase_started"):
							rec.pop(key)
					try:
						current = _loop_record()
						if (current and current["pid"] != rec["pid"]) or _lease_lost(lease_path, tok):
							return
						_write_json(_pid_file(), rec)
						if not name and sum(times.values()) >= SLOW_TICK_SECONDS:
							longest = max(times, key=times.get)
							api.log("task loop: slow tick (%.1f s), longest phase %s (%.1f s)" %
							        (sum(times.values()), longest, times[longest]))
					except Exception:
						pass

				while True:
					times = {}
					rec["tick_started"] = time.time()
					phase("owner check")
					verdict, lock = _owner_verdict(M, fence)
					if verdict not in ("ok", "unknown"):
						return 0
					if verdict == "ok":
						if _loop_stopped(pause):
							return 0
						try:
							rec["skip"], _, rec["error"], since = _loop_tick(M, lock, since, tok, phase)
						except Exception as ex:
							rec["error"] = _short_error(ex)
							print("task-loop: %s" % rec["error"], file=sys.stderr)
					# Kit files changed (an install or update): once they stay unchanged for one more tick, start a fresh loop
					# (it waits for this loop's lease) and end this one. Not while an install is pending.
					phase("update check")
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
					phase(None)
					interval = _loop_settings(M.CONFIG)["interval_seconds"]
					saved = _read_json(api.state_path("reconcile.json")) or {}
					age = time.time() - (_num(saved.get("verified_at")) or 0) if isinstance(saved, dict) else 60
					interval = min(interval, (60 - age) if 0 <= age < 60 else 60)
					while interval > 0:
						step = min(1, interval)
						time.sleep(step)
						interval -= step
						if _suspended() or _owner_verdict(M, fence)[0] not in ("ok", "unknown") or _loop_stopped(pause) \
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
		if state == "unknown":
			return None
		if state == "alive" and rec.get("fence_token") == fence:
			delay = _loop_progress(rec, time.time(), M.CONFIG).get("delay")
			if delay and _notify_ok("loop-delay", WARN_GAP_SECONDS):
				return WARNING_PREFIX + delay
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
				text += " (heartbeat %s ago)" % _pc().format_seconds(max(0, time.time() - beat))
			if state != "unknown" and not _loop_stopped(pause):
				progress = _loop_progress(rec, time.time(), M.CONFIG)
				if progress.get("delay"):
					text += "; " + progress["delay"]
				elif progress.get("phase"):
					text += "; %s for %.1f s" % (progress["phase"], progress["phase_age"])
		else:
			spawned = _read_json(api.state_path("task-loop-spawned.json"))
			when = _num(spawned.get("time")) if isinstance(spawned, dict) else None
			text = "starting (started %s ago, no heartbeat yet)" % _pc().format_seconds(max(0, time.time() - when)) if when is not None and 0 <= time.time() - when < 30 and not _loop_stopped(pause) else "not running"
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
		blockers = {}
		held = []
		if owner:
			try:
				activity = {}
				skip, _, blockers = loop_status_snapshot(api, M, owner, activity)
				held = list(_held_tasks(activity))
			except Exception as ex:
				skip = "check failed (%s)" % _short_error(ex)
			if skip and skip != "paused":
				text += "; pushes skipped: %s" % skip
		else:
			text += "; no verified master here"
		print("task loop: " + text)
		if owner and owner.get("provider") == "gpt" and owner.get("thread_id"):
			wake = _wake_record(api.state_path(WAKE_FILE), owner)
			if wake is None:
				print("Codex wake warning: unreadable delivery record, reminders suspended")
			elif wake:
				print(_wake_summary(wake))
		for tid, wait in list(blockers.items()) + held:
			print(f"{WAITING_PREFIX}T{tid} — {wait['reason']} | retry when {wait['retry_when']}")
		return 0

	def on_prompt_loop(prompt, data):
		"""Prompt hook: add the task-loop lines (parallel start, stalled, finished agents) and a restart notice for a missing loop;
		the prompt hook shows each line again only when it changed. Warning and error lines repeat at most every WARN_GAP_SECONDS."""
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
		         if (not l.startswith((WARNING_PREFIX, ERROR_PREFIX, REVIEW_PREFIX))
		             or _notify_ok("prompt:" + l, 86400 if l.startswith(REVIEW_PREFIX) else WARN_GAP_SECONDS))]
		try:
			heal = _heal_loop(M, owner, skip)
		except Exception:
			heal = None
		return lines + [l for l in (heal,) if l] or None	# the unread-inbox line comes from the main context hook

	def _waiting_posts(M, owner):
		"""(number, post) of the unread posts of others; empty when unreadable."""
		try:
			posts, cur = M.read_inbox()
			own = getattr(M, "_inbox_own", None)
			return [(e["inbox_id"], e) for e in posts[cur:] if not e.get("handled") and not (own and own(e, owner))]
		except Exception:
			return []

	def _stop_due(M, owner, waiting):
		"""May the inbox line block this stop now? Yes when unknown."""
		try:
			from smk.session import batching
			return batching.stop_due(waiting, owner, M.CONFIG)
		except Exception:
			return True

	def _count_stop(M, owner, posts):
		"""Record one blocked stop and the posts it announced."""
		try:
			from smk.session import batching
			batching.count("stop")
			if posts:
				batching.mark_delivered(owner.get("fence_token"), [i for i, _e in posts])
		except Exception:
			pass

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
		lines = _saved_lines(api.state_path(LINES_FILE), M, owner, api.state_dir)
		if lines is None:
			try:
				lines = _loop_snapshot(api, M, owner)[1]
			except Exception:
				lines = []
		gap = _loop_settings(M.CONFIG)["stop_gap_seconds"]
		cands = [l for l in lines if _loop_blocking(l) and _finished_due(l)]
		inbox = _inbox_line(M, owner)
		waiting = _waiting_posts(M, owner) if inbox else []
		active = bool(isinstance(data, dict) and data.get("stop_hook_active"))
		chain_path = api.state_path(STOP_CHAIN_FILE)
		saved = _read_json(chain_path) if active else None
		shown = [l for l in saved.get("lines") or [] if isinstance(l, str)] if isinstance(saved, dict) else []
		out = [l for l in cands if _key(l) not in shown and _notify_due("stop:" + _key(l), gap)]
		# The inbox line waits for the wake window unless the stop is blocked anyway.
		if inbox and _key(inbox) not in shown and _notify_due("stop:" + _key(inbox), gap) and (out or _stop_due(M, owner, waiting)):
			out.append(inbox)
		try:
			if out or not active:
				_write_json(chain_path, {"lines": shown + [_key(l) for l in out], "ts": time.time()})
		except Exception:
			if active:
				return None	# the chain cannot be recorded: never risk an endless block
		_notify_mark(["stop:" + _key(l) for l in out] + _finished_keys(out))
		if out:
			_count_stop(M, owner, waiting if inbox in out else [])
		return out or None

	def on_master_claim(payload):
		"""Autostart after claim unless stopped, paused, disabled, unverified, already running or already
		starting. An unreadable pause file is removed (it would otherwise keep the loop off without a reason)."""
		if _suspended():
			return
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
		from smk.base import bounds
		usage = (
			'usage: master.py t-reg --title "short title" --est <duration> '
			'[--importance critical|high|medium|low] [--state idle|in_progress|blocked|review] '
			'[--pct 0..100] [--category C] [--source S] [--batch ID] [--only-provider P] [--after DEPENDENCIES] [--by NAME] [--note "..."] "task description"'
		)
		args = list(raw_args)
		try:
			_main()._submod("ledger")
			from smk.ledger import progress
			preferences = progress.preferences(_pop_opt(args, "--pref-provider"), _pop_opt(args, "--pref-model"))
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
			est_sec = bounds.estimate(parse_duration, est_raw)
			bounds.check_length("title", title, bounds.TITLE_MAX)
			bounds.check_length("task text", " ".join(args), bounds.TEXT_MAX)
			norm_imp = normalize_importance(imp_raw)
			norm_state = normalize_state(state_raw)
			pct_val = int(pct_raw) if pct_raw is not None else None
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n")
			return 2

		from smk.ledger import progress
		ledger = _main()._submod("ledger")
		category = ledger.check_choice(category, ledger.T_CATEGORIES, "--category")
		only_provider = ledger._only_provider_arg(only_provider) if only_provider else None
		if only_provider == "none":
			print("usage: --only-provider needs a provider id", file=sys.stderr)
			return 2
		fields = dict(state=norm_state, est_seconds=est_sec, progress_pct=pct_val, actor=actor, note=note, is_registration=True)
		with progress.command(importance=norm_imp, _progress=fields, **preferences):
			tid = ledger.t_add(" ".join(args), title, source or "user", added, category, batch,
			                   only_provider=only_provider, after=after, est=est_raw)
		view = compute_view(progress.row(progress.load().values, tid))
		print(_format_task_line(view, title=title))
		return 0

	def cmd_t_est(raw_args):
		"""Run `t-est`: update the estimate, progress, importance or state of a task."""
		from smk.base import bounds
		usage = (
			"usage: master.py t-est N[,N] [--est <dur> | --remaining <dur>] [--pct 0..100] "
			"[--importance critical|high|medium|low] [--state idle|in_progress|blocked|review|done|failed] "
			"[--on DEPENDENCIES] [--by NAME] [--note '...']"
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
			on = _pop_opt(args, "--on")
			actor = _pop_opt(args, "--by") or os.environ.get("SMK_ACTOR") or "agent"
			note = _pop_opt(args, "--note")
			if not args:
				raise ValueError("missing task id N")
			numbers = list(dict.fromkeys(_parse_task_id(raw) for raw in args[0].split(",")))
			tid = numbers[0]
			if len(numbers) > 1 and (state_raw is None or on is not None):
				raise ValueError("multiple task IDs require --state and cannot use --on")
			if len(args) > 1 and note is None:
				note = " ".join(args[1:])
			if est_raw is not None and rem_raw is not None:
				raise ValueError("pass either --est (total) or --remaining, not both")
			est_sec = bounds.estimate(parse_duration, est_raw) if est_raw is not None else None
			rem_sec = parse_duration(rem_raw) if rem_raw is not None else None
			pct_val = int(pct_raw) if pct_raw is not None else None
			norm_imp = normalize_importance(imp_raw) if imp_raw is not None else None
			norm_state = normalize_state(state_raw) if state_raw is not None else None
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n{usage}\n")
			return 2

		if on is not None:
			if norm_state not in (None, "blocked") or "--on" in args:
				print("Use one --on list with --state blocked or omit --state.", file=sys.stderr)
				return 2
			# Replay owns the block. An independent progress hold must survive the release.
			norm_state = None
		elif est_sec is None and rem_sec is None and pct_val is None and norm_imp is None and norm_state is None and note is None:
			sys.stderr.write(f"error: provide at least one of --est, --remaining, --pct, --importance, --state, --on, or --note\n{usage}\n")
			return 2

		if state_raw is not None and str(state_raw).strip().lower() == "paused":
			sys.stderr.write(f"note: progress state 'paused' is stored as 'blocked'; `master.py t-pause {tid}` pauses the task itself\n")
		fields = dict(state=norm_state, importance=norm_imp, est_seconds=est_sec, remaining_seconds=rem_sec,
		              progress_pct=pct_val, actor=actor, note=note)
		if on is not None:
			_main()._submod("ledger")
			from smk.ledger import progress
			with progress.command(_progress={k: v for k, v in fields.items() if v is not None}):
				_main()._submod("ledger").t_block(tid, on, note or "")
			views = [compute_view(progress.row(progress.load().values, tid))]
		else:
			views = write_progress(numbers, **fields)
		if views is None:
			message = f"T{tid} is not open for progress updates or changed." if len(numbers) == 1 else "A selected task is missing, closed or changed; no progress was updated."
			print(message + " Check t-show before retrying.", file=sys.stderr)
			return 1
		if (norm_state in ("review", "blocked", "in_progress") or on is not None) and hasattr(_main(), "ack_matching"):
			for n in numbers:
				_main().ack_matching("task-loop", f"T{n}")
		titles = _load_ledger_titles(project_dir)
		for tid, view in zip(numbers, views):
			meta = titles.get(tid, {})
			title = meta.get("title", "")
			if meta.get("after") and meta["ledger_status"].startswith("BLOCKED: waits for "):
				view = dict(view, state="blocked")
			elif norm_state == "blocked" and not meta.get("after"):
				print(f"hint: record a dependency with t-block {tid} --on T123 or t-est {tid} --state blocked --on T123")
			print(_format_task_line(view, title=title))
			if view.get("state") != "done" and view.get("est_seconds"):
				try:
					hint = _main()._submod("reporting").estimate_hint_task(tid, view["est_seconds"])
				except Exception:
					hint = None
				if hint:
					print("  " + hint[1])
		return 0

	def cmd_t_snooze(args):
		"""Delay stall warnings for a running task without recording a progress update."""
		try:
			if len(args) != 2 or not args[1].isdecimal():
				raise ValueError
			tid, seconds = _parse_task_id(args[0]), int(args[1])
			if not 0 < tid < 2 ** 63 or seconds <= 0:
				raise ValueError
			until = time.time() + seconds
			end = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until))
		except (ValueError, OverflowError, OSError):
			print("usage: master.py t-snooze N SECONDS (positive integers)", file=sys.stderr)
			return 2
		master = _main()
		owner = _loop_owner(master)
		if not owner:
			print("t-snooze requires the verified master", file=sys.stderr)
			return 1
		with open(master.GUARD, "a+") as guard:
			master.lock_ex(guard)
			if _loop_owner(master) != owner:
				print("t-snooze: master changed", file=sys.stderr)
				return 1
			def snooze(titles):
				"""Snooze stall alerts for an open, unheld task in progress."""
				from smk.ledger import progress
				meta = titles.get(tid, {})
				def build(state, put):
					"""Stage the snooze deadline if the task remains in progress."""
					key = f"T{tid}/progress"
					value = state.values.get(key, {})
					if value.get("state") != "in_progress":
						return None
					put[key] = dict(value, snooze_until=until)
					return True
				return (meta.get("open") and not meta["ledger_status"].lower().startswith(HELD_STATUS)
				        and progress.write(build, by="master", op="snooze"))
			if not _with_ledger_snapshot(project_dir, master, snooze):
				print(f"t-snooze: T{tid} is not in progress", file=sys.stderr)
				return 1
		print(f"T{tid} stalls snoozed until {end}")
		return 0

	def cmd_t_progress(raw_args):
		"""Print task progress (options --all, --json, --next, --history N); returns the exit code."""
		args = list(raw_args)
		if "--repair" in args:
			if args != ["--repair"]:
				print("usage: master.py t-progress --repair", file=sys.stderr)
				return 2
			master = _main()
			with open(master.GUARD, "a+") as guard:
				master.lock_ex(guard)
				master._submod("ledger")
				from smk.ledger import store
				store.master_only_write("progress repair", locked=True)
				changed, skipped = _with_ledger_snapshot(project_dir, master, repair_closed_progress)
			print("repaired closed task progress: " + (", ".join(f"T{tid}" for tid in changed) or "none"))
			if skipped:
				print("progress revision changed; repair skipped: " + ", ".join(f"T{tid}" for tid in skipped), file=sys.stderr)
				return 1
			return 0
		show_all = "--all" in args
		as_json = "--json" in args
		next_only = "--next" in args
		args = [a for a in args if a not in ("--all", "--json", "--next")]
		try:
			hist_raw = _pop_opt(args, "--history")
		except ValueError as ex:
			sys.stderr.write(f"error: {ex}\n")
			return 2

		titles = _load_ledger_titles(project_dir)

		if hist_raw is not None:
			try:
				tid = _parse_task_id(hist_raw)
			except ValueError as ex:
				sys.stderr.write(f"error: {ex}\n")
				return 2
			from smk.ledger import progress
			keys = ("updated_at", "updated_by", "state", "importance", "progress_pct", "est_seconds", "remaining_seconds", "note")
			rows = [tuple(row.get(k) for k in keys) for row in progress.history(tid)]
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

		agents = _agent_entries(os.path.join(api.state_dir, "procs.json"))
		stored = _rows_by_id(project_progress(_read_progress_rows(), titles, agents, project_dir, _main()))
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
			here = (_main().read_lock() or {}).get("provider") or _main().P.env_provider_hint() or _main().P.DEFAULT_PROVIDER
			unusable = _unusable_providers(titles, _main(), api.state_dir, here)
			rows = list(stored.values())
			eligible = _loop_tasks(titles, rows, now, agents=agents, project_dir=project_dir, provider=here, unusable=unusable)
			held = _busy_tasks(agents, project_dir) | set(_agents_done_tasks(titles, rows, agents, project_dir))
			ready = set(eligible["pending"]) - held
			pending = [v for v in views if v["task_id"] in ready]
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

	def on_agent_add(payload):
		"""Link a newly registered agent to its tasks in the progress table."""
		tasks = payload.get("tasks") or []
		agent = payload.get("agent") or "agent"
		if not tasks:
			return
		updates = []
		est_raw = str(payload.get("est") or "").strip()
		try:
			est_sec = parse_duration(est_raw) if est_raw else None
		except ValueError:
			est_sec = None
		missing = []
		entries = _agent_entries(os.path.join(api.state_dir, "procs.json"))
		master = _main()
		titles = _load_ledger_titles(project_dir, master)
		rows = _rows_by_id(_read_progress_rows())
		for tid in tasks:
			matches = [e for e in entries if e.get("agent") == agent and tid in _tasks_of(e)]
			if len(matches) != 1:
				continue
			entry = matches[0]
			row = rows.get(tid)
			has_est = bool(row and row.get("est_seconds"))
			if tid not in titles or _ledger_closed(titles[tid]) or titles[tid]["ledger_status"].lower().startswith(HELD_STATUS):
				continue
			if (entry.get("run_id") and payload.get("run_id", entry["run_id"]) == entry["run_id"]
			        and _facts(entry, project_dir, _main())["active"]
			        and (row is None or row.get("state") == "idle" or row.get("origin") == "loop" and row.get("state") != "blocked"
			             or row.get("origin") == "agent" and row.get("owner_run") != entry["run_id"])):
				updates.append((tid, dict(state="in_progress", actor=agent, note=f"started by {agent}", origin="agent",
				                          owner_run=entry["run_id"], expected=row, est_seconds=None if has_est else est_sec)))
			elif est_sec and not has_est:
				updates.append((tid, dict(est_seconds=est_sec, actor=agent, expected=row)))
			if not has_est and not est_sec:
				missing.append("T%d" % int(tid))
		if updates:
			def checked(current):
				"""Save agent progress updates if the task and registry snapshots still match."""
				if (all(current.get(tid) == titles[tid] for tid, _ in updates)
				        and entries == _agent_entries(os.path.join(api.state_dir, "procs.json"))):
					_save_updates(updates)
			with open(master.GUARD, "a+") as guard:
				master.lock_ex(guard)
				_with_ledger_snapshot(project_dir, master, checked)
		if missing:
			print("hint: %s has no estimate; add --est 30m (agent-add) or t-est N --est 30m, else the dashboard shows an estimate from similar tasks" % ", ".join(missing))

	def status_summary():
		"""Return the task progress lines for the status output."""
		titles = _load_ledger_titles(project_dir)
		rows = _read_progress_rows()
		stored = _rows_by_id(project_progress(rows, titles, _agent_entries(os.path.join(api.state_dir, "procs.json")),
		                                     project_dir, _main()))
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
			f"--remaining <dur> --by {job} --note \"<milestone>\"` (safe for sub-agents; it changes the shared ledger)."
		)

	api.command(
		"t-reg",
		cmd_t_reg,
		help="register a new task with an initial time estimate, importance, and status (wraps t-add)",
		args='--title T --est DUR [--importance critical|high|medium|low] [--state S] [--pct P] [--category C] "TASK"',
		min_args=1,
		writes=True,
	)
	api.command(
		"t-est",
		cmd_t_est,
		help="update a task's time estimate, remaining time, importance, progress %, or status (master or sub-agent)",
		args="N[,N] [--est DUR | --remaining DUR] [--importance I] [--pct 0..100] [--state S] [--on DEPENDENCIES] [--by NAME] [--note TEXT]",
		min_args=1,
		writes=True,
	)
	api.command(
		"t-progress",
		cmd_t_progress,
		help="show tasks ordered by importance with progress bars, status, elapsed/remaining time, and ETA",
		args="[--all] [--json] [--next] [--history N] | --repair",
		min_args=0,
	)
	api.command("t-snooze", cmd_t_snooze, args="N SECONDS", help="delay stall and quiet-agent warnings for a running task (master only)", min_args=2, writes=True)
	api.command("task-loop-check", cmd_loop_check, args="[--pause | --resume]", help="check pending tasks and progress stalls (task_loop.stall_seconds) once using local quota")
	api.command("task-loop", cmd_task_loop, args="start | stop | status", help="background loop that pushes the master (inbox) about pending and stalled tasks; stop = off until start (also across re-claims)")
	api.on_prompt(on_prompt_loop)
	api.on_stop(on_stop_loop)
	api.on("master_claim", on_master_claim)

	def service_check():
		"""The task loop in the list of master services: its pid record and the fence it runs for (it starts and stops by itself)."""
		rec = _loop_record()
		if not rec:
			if _loop_stopped(api.state_path(PAUSE_FILE)):
				return {"state": "stopped", "detail": "task-loop stop"}
			fence = (_main().read_lock() or {}).get("fence_token")
			return {"state": "dead", "detail": "starting" if _waiter_pending(fence) else "started by claim and the prompt hook"}
		state = _loop_state(rec)
		return {"state": "unknown" if state == "hung" else state, "pid": rec["pid"], "owner": {"fence": rec.get("fence_token")},
		        "detail": "heartbeat late" if state == "hung" else ""}

	if hasattr(api, "service"):	# kit versions with master services
		api.service("task-loop", service_check, managed=False)
	api.on("loop_tick", on_wake_tick, interval_seconds=1)
	def on_worker_exit(payload):
		"""Apply only a correction linked to the exact exiting run, under the ledger guard."""
		master = _main()
		if not payload.get("tasks") or not hasattr(master, "GUARD"):
			return
		with open(master.GUARD, "a+") as guard:
			master.lock_ex(guard)
			if master._submod("ledger").ledger_damaged_lines():
				return
			titles = _load_ledger_titles(project_dir, master)
			scope = {t: titles[t] for t in payload["tasks"] if t in titles and titles[t].get("open")}
			reconcile_owners(os.path.join(api.state_dir, "procs.json"), project_dir, scope,
			                 fence=master.current_fence_token())

	api.on("agent_add", on_agent_add)
	api.on("worker_started", on_agent_add)
	api.on("worker_exited", on_worker_exit)
	api.on("agent_done", on_worker_exit)
	api.on_status(status_summary)
	api.brief_pitfalls(brief_pitfall)
