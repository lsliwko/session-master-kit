"""Recurring task nudges of the master's task loop (session-master kit submodule, lazy-loaded by master.py).

An entry of `task_loop.recurring` adds one dated task to the ledger when it is due; the task loop then nudges the master about it like
about any other pending task. Opt-in: without the config key nothing runs and nothing is written.

Config (project config file):
  "task_loop": {"recurring": [{"preset": "kit-enhancements"},
                              {"id": "review", "title": "Weekly review", "text": "...", "every_hours": 168, "project": "Docs",
                               "priority": "low", "kind": "docs", "ask_providers": ["claude", "gpt"]}]}
  id            name of the entry (letters, digits, "." "_" "-"); the ledger source of its tasks is "recurring:<id>"
  preset        start from a built-in entry (see PRESETS); keys of the entry replace the preset's. Preset context-files appends the
                bytes of every file loaded at session start and of the MCP configurations, with the change since its last run
  text          task text (required); title (default: the id) gets the date appended, e.g. "Weekly review (2026-01-31)"
  every_hours   default 24, at least 0.0833 (5 minutes), 0.5 = every 30 minutes; or window "HH:MM-HH:MM" (local time, one run per day
                inside the window; "HH:MM" = from then until the end of the day)
  cron          instead of the two above: a crontab line of five fields in local time (see crontab.py)
  project, priority, kind   optional: ledger project, `[priority: X]` in the text, kind of the allowance reserve rules
  ask_providers "top" (every enabled provider) or a list of provider ids: the task text names the top model of each provider that is
                usable now (installation, enablement, allowance, reserve rules); the others are listed with the reason
  enabled       false switches the entry off
  mode          "tasks" (default) adds a ledger task; "questions" posts one nudge to the master's inbox that names the open questions
                to review (no task, no agent; preset question-review, see question_review.py). Extra keys of this mode:
                min_age_hours (default 24: only questions asked or changed longer ago are named), stale_days (default 7: hint
                "asked more than N days ago"). Nothing is posted while there is no such question or while the previous nudge is unread.
Rules: never a second open task of one entry; after a long sleep or a restart one catch-up task at most; the last run and failed attempts are kept in
STATE/recurring-nudges.json (atomic write) under a lease, so several loops or sessions add one task; the loop calls `loop_step` only
while it is neither paused nor disabled. An invalid entry is skipped with one warning.
Python standard library only."""
import contextlib
import io
import json
import os
import re
import sys
import time
from types import SimpleNamespace
from smk.base.binding import for_master
from smk.ledger import access
from smk.base import bounds
from smk.base.errors import KitError
from smk.base import timefmt
from smk.upkeep import crontab

M = globals().get("M")	# injected by master._submod()

DEFAULT_HOURS = 24.0
MIN_SECONDS = 300	# the one lower limit of a schedule, also for the dashboard
WARN_REPEAT_S = 7 * 86400
RETRY_MIN_S = 60
RETRY_MAX_S = 3600
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
WINDOW_RE = re.compile(r"(\d{1,2}):(\d{2})(?:-(\d{1,2}):(\d{2}))?$")
KNOWN_KEYS = ("id", "preset", "title", "text", "every_hours", "window", "cron", "project", "priority", "kind", "ask_providers", "enabled", "mode", "min_age_hours", "stale_days")

KIT_ENHANCEMENTS_TEXT = (
	"Daily Session Master Kit improvement round. 1. Ask each top model below for a few ranked, small, testable kit improvements "
	"(read-only, public kit content only, no project data). 2. Drop duplicates of ideas done, open or declined (check ledger, changelog, open "
	"tasks). 3. Pick the best within each allowance. 4. Implement in copies with tests, merge. Publishing a release is NOT part "
	"of this task and needs approval.")
QUESTION_REVIEW_TEXT = "Review of the open questions for relevance."
CONTEXT_FILES_TEXT = (
	"Daily check of the files every session loads at start (sizes below): AGENTS.md first, then enabled providers' instruction files "
	"(CLAUDE.md, GEMINI.md, their imports), handover, memory index, skill descriptions, MCP tool lists. 1. No file grown over about "
	"5 % since the last run and nothing stale: close with one line. 2. Else shorten copies: remove duplicates, outdated state, "
	"finished work, dead links; move long texts to a topic document, leave a link. Every rule keeps its meaning and stays findable; "
	"list where each removed line went. 3. Back up before installing. Dropping or changing a rule needs the user's approval.")
PRESETS = {
	"kit-enhancements": {"id": "kit-enhancements", "title": "Session Master Kit enhancements", "text": KIT_ENHANCEMENTS_TEXT,
	                     "every_hours": 24, "project": "Session Master Kit", "priority": "low", "kind": "kit", "ask_providers": "top"},
	"question-review": {"id": "question-review", "title": "Question review", "text": QUESTION_REVIEW_TEXT, "every_hours": 24,
	                    "mode": "questions", "min_age_hours": 24, "stale_days": 7},
	"context-files": {"id": "context-files", "title": "Shorten the files loaded in every session", "text": CONTEXT_FILES_TEXT,
	                  "every_hours": 24, "mode": "tasks", "priority": "low"},
}


def _num(val):
	"""Return VAL when it is a finite number (not a bool), else None."""
	return val if isinstance(val, (int, float)) and not isinstance(val, bool) and val == val and abs(val) != float("inf") else None


def parse_window(raw):
	"""Return (start minute, end minute or None) of a window text "HH:MM-HH:MM" or "HH:MM", else None."""
	m = WINDOW_RE.match(str(raw or "").strip())
	if not m:
		return None
	nums = [int(x) if x is not None else None for x in m.groups()]
	if nums[0] > 23 or nums[1] > 59 or (nums[2] is not None and (nums[2] > 23 or nums[3] > 59)):
		return None
	start = nums[0] * 60 + nums[1]
	end = None if nums[2] is None else nums[2] * 60 + nums[3]
	if end == start:
		return None
	return start, end


def _entry(raw, index):
	"""Return (entry dict, None) for the raw config item or (None, reason)."""
	where = "task_loop.recurring[%d]" % index
	if not isinstance(raw, dict):
		return None, "%s is not an object" % where
	base = {}
	if "preset" in raw:
		preset = PRESETS.get(raw["preset"]) if isinstance(raw["preset"], str) else None
		if preset is None:
			return None, "%s: unknown preset %r (known: %s)" % (where, raw["preset"], ", ".join(sorted(PRESETS)))
		base = dict(preset)
		if "cron" in raw:
			base.pop("every_hours", None)
	e = dict(base, **{k: v for k, v in raw.items() if k != "preset"})
	unknown = [k for k in e if k not in KNOWN_KEYS]
	if unknown:
		return None, "%s: unknown key %s" % (where, ", ".join(sorted(unknown)))
	eid = e.get("id")
	if not isinstance(eid, str) or not ID_RE.match(eid):
		return None, "%s: id is missing or invalid (letters, digits, . _ -)" % where
	where = "task_loop.recurring %s" % eid
	mode = e.get("mode", "tasks")
	if mode not in ("tasks", "questions"):
		return None, "%s: mode must be \"tasks\" or \"questions\"" % where
	text = e.get("text", QUESTION_REVIEW_TEXT if mode == "questions" else None)
	if not isinstance(text, str) or not text.strip() or len(text) > bounds.REMINDER_MAX:
		return None, "%s: text must be 1 to %d characters" % (where, bounds.REMINDER_MAX)
	out = {"id": eid, "mode": mode, "text": text.strip(), "title": str(e.get("title") or eid).strip()[:120] or eid, "enabled": e.get("enabled") is not False}
	if "enabled" in e and not isinstance(e["enabled"], bool):
		return None, "%s: enabled must be true or false" % where
	if "cron" in e:
		if "every_hours" in e or "window" in e:
			return None, "%s: use only one of cron, every_hours and window" % where
		try:
			crontab.parse(e["cron"])
		except ValueError as ex:
			return None, "%s: cron: %s" % (where, ex)
		out["cron"] = e["cron"].strip()
	elif "window" in e:
		window = parse_window(e["window"])
		if window is None:
			return None, "%s: window must look like 09:00-11:00, 22:00-02:00 or 09:00 (start and end must differ)" % where
		out["window"] = window
	else:
		hours = e.get("every_hours", DEFAULT_HOURS)
		if _num(hours) is None or not MIN_SECONDS - 0.5 <= hours * 3600 <= bounds.SECONDS_MAX:	# in whole seconds, so 0.0833 is 5 minutes
			return None, "%s: every_hours must be a number from %.4f (%d minutes) to %d" % (where, MIN_SECONDS / 3600, MIN_SECONDS // 60, bounds.SECONDS_MAX // 3600)
		out["every_hours"] = float(hours)
	for key, default in (("min_age_hours", 24.0), ("stale_days", 7.0)):
		if key in e and mode != "questions":
			return None, "%s: %s belongs to mode \"questions\"" % (where, key)
		if mode == "questions":
			val = e.get(key, default)
			if _num(val) is None or val <= 0:
				return None, "%s: %s must be a number above 0" % (where, key)
			out[key] = float(val)
	for key in ("project", "priority", "kind"):
		if e.get(key) is not None:
			if not isinstance(e[key], str) or not e[key].strip():
				return None, "%s: %s must be a non-empty text" % (where, key)
			out[key] = e[key].strip()
	if "project" in base and "project" not in raw:
		out["preset_project"] = True
	ask = e.get("ask_providers")
	if ask is not None:
		if ask != "top" and not (isinstance(ask, list) and ask and all(isinstance(x, str) and x.strip() for x in ask)):
			return None, "%s: ask_providers must be \"top\" or a list of provider ids" % where
		out["ask_providers"] = ask if ask == "top" else [x.strip() for x in ask]
	if raw.get("preset") == "context-files" and mode == "tasks":
		out["measure_files"] = True
	return out, None


def settings(config=None, *, include_source=False):
	"""Return (entries, warnings) of the `task_loop.recurring` list; invalid entries and repeated ids are skipped with a warning."""
	cfg = M.CONFIG if config is None else config
	if config is None and isinstance(cfg.get("task_loop"), dict) and "recurring" in cfg["task_loop"]:
		from smk.upkeep import nudges
		cfg = nudges.effective_config(cfg, M.P.saved_settings(M.STATE, cfg))
	loop = cfg.get("task_loop") if isinstance(cfg, dict) else None
	raw = loop.get("recurring") if isinstance(loop, dict) else None
	if raw is None:
		return [], []
	if not isinstance(raw, list):
		return [], ["task_loop.recurring must be a list"]
	entries, warnings, seen = [], [], set()
	for i, item in enumerate(raw):
		e, why = _entry(item, i)
		if e is None:
			warnings.append(why)
		elif e["id"] in seen:
			warnings.append("task_loop.recurring: id %s is used twice, the second entry is ignored" % e["id"])
		else:
			seen.add(e["id"])
			if include_source:
				e["source"] = "system" if "preset" in item else "user"
			entries.append(e)
	return entries, warnings


def _state_path():
	"""Return the path of the state file (last run per entry, warnings already shown)."""
	return os.path.join(M.STATE, "recurring-nudges.json")


def _read_state():
	"""Return the state dict (empty when missing or unreadable)."""
	try:
		with open(_state_path(), encoding="utf-8") as f:
			d = json.load(f)
	except (OSError, ValueError):
		return {}
	return d if isinstance(d, dict) else {}


def _write_state(st):
	"""Write the state atomically; never raises."""
	try:
		os.makedirs(M.STATE, exist_ok=True)
		M._write_state_json(_state_path(), st)
		return True
	except Exception:
		return False


def source_of(entry):
	"""Return the ledger source text of the tasks of ENTRY."""
	return "recurring:" + entry["id"]


def open_task(entry, rec=None, dry_run=False, *, inbox=None):
	"""Return the number of the open task of ENTRY (paused ones count), or None. A "questions" entry has no task: it returns the
	number of its last inbox post while the master has not read it (REC = its state record), else None."""
	if entry.get("mode") == "questions":
		post = _num((rec or {}).get("post"))
		if post is not None:
			posts, cur = inbox if inbox is not None else M.read_inbox(dry_run=dry_run)
			if any(p.get("inbox_id", i) == int(post) and not p.get("handled") for i, p in enumerate(posts[cur:], cur + 1)):
				return int(post)
		return None
	led = access.current(M._submod)
	for block in led.t_load()[1]:
		if led.q_field(block, "Source") == source_of(entry):
			return led.t_num(block)
	return None


def _added_task(entry, rec):
	"""Find an add saved during a failed attempt, even if the task has already closed."""
	attempt = _num(rec.get("last_attempt"))
	if attempt is None:
		return None
	led = access.current(M._submod)
	prior = _num(rec.get("task")) or 0
	for ev in reversed(led.ledger_events()):
		if ev.get("kind") == "t" and ev.get("event") == "add" and ev.get("source") == source_of(entry) and ev["id"] > prior:
			if (timefmt.parse_local(ev.get("ts")) or 0) >= int(attempt):  # ledger timestamps have second precision
				return ev["id"]
	return None


def _last(entry, rec):
	"""Time from which the next run of ENTRY counts: its last run, for a cron line without one the time the loop first saw it."""
	return _num(rec.get("last")) if "cron" in entry or _ran(rec) else None


def _ran(rec):
	"""Whether the state record REC holds a run: the one of a cron line only seen so far has no task and no post."""
	return "task" in rec or "post" in rec


def _day_start(now, minute, days=0):
	"""Epoch of local MINUTE, offset by calendar days so daylight saving changes are respected."""
	t = time.localtime(now)
	return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + days, minute // 60, minute % 60, 0, 0, 0, -1))


def decide(entry, last, task, now):
	"""Return (due, text, next epoch or None): whether ENTRY runs at NOW, the reason in words, and the earliest next run.
	LAST = epoch of the last run (None = never), TASK = number of its still open task (None = none)."""
	if not entry["enabled"]:
		return False, "off", None
	if _num(last) is not None and last > now + 60:
		last = now	# the clock went back: count from now
	if "cron" in entry:
		nxt = crontab.next_after(crontab.parse(entry["cron"]), now if last is None else last)
		if nxt is None:
			return False, "no further run", None
		if last is not None and nxt <= now:
			nxt = now
	elif "window" in entry:
		start, end = entry["window"]
		wraps = end is not None and end < start	# over midnight: it closes on the next day
		day = -1 if wraps and now <= _day_start(now, end) else 0	# still in the window that opened yesterday
		begin = _day_start(now, start, days=day)
		if now < begin:
			nxt = begin
		elif last is not None and last >= begin:
			nxt = _day_start(now, start, days=day + 1)
		elif end is not None and now > _day_start(now, end, days=day + wraps):
			nxt = _day_start(now, start, days=day + 1)
		else:
			nxt = now
	else:
		nxt = now if last is None else last + entry["every_hours"] * 3600
	if task is not None:
		return False, ("nudge #%d is still unread" if entry.get("mode") == "questions" else "T%d is still open") % task, max(nxt, now)
	if nxt > now:
		return False, "not due", nxt
	return True, "due", now


def provider_report(entry):
	"""Return ([(provider id, top model)], [(provider id, reason)]): providers usable now and those left out, for entry["ask_providers"]."""
	ask = entry.get("ask_providers")
	if not ask:
		return [], []
	from smk.usage import provider_quota
	P, pq = M.P, for_master(provider_quota, M._submod)
	cfg = M.CONFIG
	settings_ = P.saved_settings(M.STATE, cfg)
	try:
		master = ((M.read_lock() or {}).get("provider") or "").lower() or None
	except Exception:
		master = None
	if ask == "top":
		listed = [p for p in settings_.get("enabled_providers") or [] if p in P.PROVIDERS]
		ids = listed if listed and not settings_.get("follow_master_only", True) else [master or P.env_provider_hint() or P.DEFAULT_PROVIDER]
		ids = [p.NAME for p in P.iter_providers(ids)]
	else:
		ids = list(dict.fromkeys(P.canonical_provider(x) for x in ask))
	tiers = P.model_tiers(cfg, settings_)
	used, left = [], []
	for pid in ids:
		top = (tiers.get(pid) or {}).get("top")
		ok, why = pq.provider_usable(pid, M.STATE, cfg, settings_, master, kind=entry.get("kind"))
		if not ok:
			left.append((pid, why))
		elif not top:
			left.append((pid, "no top model is configured"))
		else:
			if pid in P.LOCAL_PROVIDERS:
				try:
					status, models = P.local_models(pid, timeout=0.5)
				except Exception:
					status, models = "unavailable", []
				if status not in ("available", "empty"):
					left.append((pid, "local model list unavailable"))
					continue
				if not P.model_installed(pid, top, models):
					left.append((pid, f"top model '{top}' is not installed"))
					continue
			used.append((pid, top))
	return used, left


MCP_CONFIGS = (".mcp.json", ".codex/config.toml", ".cursor/mcp.json", "opencode.json", ".kiro/settings/mcp.json",
               ".roo/mcp.json")	# project MCP configurations: their servers load tools into every session


def context_sizes():
	"""Return [(name, bytes)] of the files every session loads at start (as `master.py start-load` lists them, AGENTS.md first) and of
	the project MCP configurations. Missing files are left out; a failed measurement returns []."""
	try:
		from smk.session import handover, home
		paths = handover.start_load_paths() + [os.path.join(home.REPO, f) for f in MCP_CONFIGS]
	except Exception:
		return []
	paths.sort(key=lambda p: os.path.basename(p) != "AGENTS.md")
	out = []
	for p in paths:
		try:
			out.append(((home.rel_repo_path(p) if p.startswith(home.REPO) else p).replace(os.sep, "/"), os.path.getsize(p)))
		except OSError:
			pass
	return out


def sizes_text(sizes, prev):
	"""Return the size report for the task text: bytes per file and the change against PREV ({name: bytes} of the last run)."""
	if not sizes:
		return "\nSizes: not measured (the kit could not read the files)."
	prev = prev if isinstance(prev, dict) else {}
	lines = ["\nSizes now in bytes" + (" (change since the last run):" if prev else " (first run):")]
	for name, n in sizes:
		old = _num(prev.get(name))
		lines.append("%s: %d" % (name, n) + ("" if not prev else " (new)" if old is None else " (%+d, %+.1f %%)" % (
			n - old, 100.0 * (n - old) / old) if old else " (%+d)" % (n - old)))
	total, gone = sum(n for _, n in sizes), [k for k in prev if k not in dict(sizes)]
	old = sum(v for v in prev.values() if _num(v) is not None)
	lines.append("Total: %d" % total + (" (%+d, %+.1f %%)" % (total - old, 100.0 * (total - old) / old) if old else ""))
	if gone:
		lines.append("Gone since the last run: " + ", ".join(gone))
	return "\n".join(lines)


def compose(entry, now, sizes=None, prev=None):
	"""Return (title, text) of the task for ENTRY at NOW. An entry of preset context-files gets the size report: SIZES and PREV (see
	sizes_text) or, when SIZES is None, measured now against the sizes kept in the state file."""
	title = "%s (%s)" % (entry["title"], timefmt.format_local(now, "%Y-%m-%d"))
	text = entry["text"]
	if entry.get("priority"):
		text += " [priority: %s]" % entry["priority"]
	if entry.get("measure_files"):
		if sizes is None:
			runs = _read_state().get("entries")
			rec = runs.get(entry["id"]) if isinstance(runs, dict) else None
			sizes, prev = context_sizes(), rec.get("sizes") if isinstance(rec, dict) else None
		text += sizes_text(sizes, prev)
	if entry.get("ask_providers"):
		used, left = provider_report(entry)
		text += "\nProviders to ask (top model of each, usable now): " + (
			"; ".join("%s: %s" % x for x in used) if used else "none is usable now, do the ranking yourself and say so")
		if left:
			text += "\nLeft out: " + "; ".join("%s (%s)" % x for x in left)
	return title, text


def add_now(entry, now, owner=None, sizes=None, prev=None):
	"""Add the task of ENTRY to the ledger; return its number. Raises RuntimeError with the reason when the ledger refuses."""
	title, text = compose(entry, now, sizes, prev)
	led = access.current(M._submod)
	project = entry.get("project")
	if entry.get("preset_project"):	# a preset's own label: the home project takes it when the list of names does not have it
		listed = led.project_names()
		project = project if not listed or listed.find(project) else None
	try:
		with contextlib.redirect_stdout(io.StringIO()):
			return led.t_add(text, title, source_of(entry), timefmt.format_local(now, "%Y-%m-%d"), project=project, recurring_owner=owner)
	except (KitError, SystemExit) as ex:
		raise RuntimeError(str(ex) if str(ex) and str(ex) not in ("0", "1", "2") else "the ledger refused the task")


def post_questions(entry, now, owner=None):
	"""Post the question-review nudge of ENTRY to the inbox; return its post number, or None when no question needs a look."""
	from smk.ledger import question_review
	qr = for_master(question_review, M._submod)
	if not access.current(M._submod).ledger_mode():
		return None
	rows, total = qr.candidates(now, entry["min_age_hours"], entry["stale_days"])
	if not rows:
		return None
	return M.post("task-loop", qr.compose(rows, total, entry["min_age_hours"]), quiet=True, owner=owner)


def _warn_lines(warnings, st, now):
	"""Return the warnings not shown within the last 7 days; mark them shown in ST."""
	shown = st.setdefault("warned", {})
	fresh = []
	for w in warnings:
		last = _num(shown.get(w))
		if last is None or not 0 <= now - last < WARN_REPEAT_S:
			fresh.append(w)
			shown[w] = now
	for w in [k for k in shown if k not in warnings]:
		del shown[w]	# a fixed entry warns again when it breaks again
	return fresh


def _retry_at(rec, now, fence):
	"""Back off within the same master fence; a new owner or a clock rollback can retry immediately."""
	if rec.get("attempt_fence", rec.get("fence")) == fence and (_num(rec.get("last_attempt")) or 0) <= now + 60:
		return _num(rec.get("next_retry"))
	return None


def _failure(rec, entry, now, fence, ex):
	"""Keep the last successful run and record a bounded exponential retry for consecutive failures."""
	count = int(_num(rec.get("failure_count", rec.get("failures"))) or 0) + 1
	message = str(ex) or type(ex).__name__
	retry = now + min(RETRY_MAX_S, RETRY_MIN_S * 2 ** min(6, max(0, count - 1)))
	_, _, nxt = decide(entry, _last(entry, rec), None, retry)
	return dict(rec, last_attempt=now, attempt_fence=fence, error=message,
	            error_category="master_lock" if "BLOCKED (master lock)" in message else "execution",
	            failure_count=count, failures=count, next_retry=nxt)


def run_due(now, only=None, force=False, owner=None):
	"""Add the due tasks under the lease. Return (log lines, state changed). ONLY = entry id to run; FORCE ignores the schedule."""
	from smk.base import suspension
	if suspension.active():
		return [], False
	entries, warnings = settings()
	st = _read_state()
	shown = dict(st.get("warned") or {})
	lines = ["WARNING: " + w for w in _warn_lines(warnings, st, now)]
	changed = st["warned"] != shown	# also when a warning is over: it is shown again when its entry breaks again
	runs = st.setdefault("entries", {})
	if not isinstance(runs, dict):
		runs = st["entries"] = {}
	fence = owner.get("fence_token") if owner is not None else M.current_fence_token()
	for e in entries:
		if only and e["id"] != only:
			continue
		rec = runs.get(e["id"]) if isinstance(runs.get(e["id"]), dict) else {}
		if "cron" in e and e["enabled"] and not force and _num(rec.get("last")) is None:
			runs[e["id"]] = dict(rec, last=now)	# first seen: only times from now on count
			changed = True
			continue
		retry = _retry_at(rec, now, fence)
		due, _, _ = decide(e, _last(e, rec), None, now)
		if not e["enabled"] or (not force and (not due or (retry is not None and retry > now))):
			continue
		key = "post" if e["mode"] == "questions" else "task"
		try:
			task = open_task(e, rec)
			if task is None and rec.get("error") and key == "task":
				task = _added_task(e, rec)
			if task is not None:
				if not rec.get("error"):
					continue
				# A write may have committed before a later step failed. Reuse the saved task.
				runs[e["id"]] = dict({"last": rec.get("last_attempt", now), "last_attempt": rec.get("last_attempt", now), key: task},
				                     **({"sizes": rec["sizes"]} if rec.get("sizes") else {}))
				lines.append("recovered recurring %s (existing %s %s)" % (e["id"], key, task))
			else:
				sizes = context_sizes() if e.get("measure_files") else None
				# Save the attempt first so the next round can recover a committed task.
				runs[e["id"]] = dict(rec, last_attempt=now, error="stopped before the result was saved")
				_write_state(st)
				n = post_questions(e, now, owner) if e["mode"] == "questions" else add_now(e, now, owner, sizes, rec.get("sizes"))
				runs[e["id"]] = {"last": now, "last_attempt": now, key: n}
				if sizes or rec.get("sizes"):
					runs[e["id"]]["sizes"] = dict(sizes) if sizes else rec["sizes"]
				if e["mode"] == "tasks":
					lines.append("added T%s: %s" % (n, e["title"]))
				elif n is not None:
					lines.append("posted #%s: %s" % (n, e["title"]))
		except Exception as ex:
			runs[e["id"]] = _failure(rec, e, now, fence, ex)
			lines.append("WARNING: recurring %s failed (%s)" % (e["id"], runs[e["id"]]["error"]))
		changed = True
		runs[e["id"]]["last_attempt"] = now
		if not _write_state(st):	# the open task still stops a second one
			lines.append("WARNING: recurring state not saved")
			changed = False
	if changed and not _write_state(st):
		lines.append("WARNING: recurring state not saved")
		changed = False
	return lines, changed


def _legacy_loop_owner():
	"""Recover the captured fence of an installed task-loop plugin using the original loop_step(now) API."""
	rec = M._read_json(os.path.join(M.STATE, "plugins", "task_progress", "task-loop.pid.json"), {})
	lock = M.read_lock()
	if not (isinstance(rec, dict) and rec.get("pid") == os.getpid() and rec.get("lstart") not in (None, "", "0")
	        and rec["lstart"] == M.proc_start_time(os.getpid())
	        and type(rec.get("fence_token")) is int and rec["fence_token"] > 0
	        and isinstance(lock, dict) and lock.get("fence_token") == rec["fence_token"]):
		raise KitError("BLOCKED (master lock): task-loop owner fence changed or cannot be verified")
	return lock  # master pid, start time and fence are checked again under GUARD by the writer


def loop_step(now=None, owner=None):
	"""One round of the master's task loop (only while it is neither paused nor disabled): add the tasks of due entries.
	Return one log line or None. Never raises. Without configuration nothing is read or written."""
	try:
		cfg = M.CONFIG.get("task_loop")
		if not isinstance(cfg, dict) or "recurring" not in cfg:
			return None
		now = time.time() if now is None else now
		try:
			with M.lease(os.path.join(M.STATE, "recurring-nudges.lease"), 30, "recurring", timeout=5):
				if owner is None and sys.argv[1:] == ["task-loop", "run"]:
					owner = _legacy_loop_owner()
				lines, _ = run_due(now, owner=owner)
		except TimeoutError:
			return None
		return "recurring: " + " | ".join(lines) if lines else None
	except Exception as ex:
		return "recurring: WARNING: %s" % (str(ex) or type(ex).__name__)


def describe(now=None, *, inbox=None):
	"""Return one dict per configured entry: id, title, state ("on"/"off"), last, task (open), next (epoch or None), why."""
	now = time.time() if now is None else now
	entries, _ = settings()
	runs = (_read_state().get("entries") or {})
	if not isinstance(runs, dict):
		runs = {}
	fence = M.current_fence_token()
	out = []
	for e in entries:
		rec = runs.get(e["id"]) if isinstance(runs.get(e["id"]), dict) else {}
		if e["mode"] == "questions" and _num(rec.get("post")) is not None and inbox is not None and inbox[1] is None:
			raise ValueError("Inbox unavailable for recurring questions")
		try:
			task = open_task(e, rec, dry_run=True, inbox=inbox)
		except Exception:
			task = None
		due, why, nxt = decide(e, _last(e, rec), task, now)
		retry = _retry_at(rec, now, fence)
		if due and retry is not None and retry > now:
			due, why, nxt = False, "retry pending", retry
		out.append({"id": e["id"], "title": e["title"], "state": "on" if e["enabled"] else "off", "last": _num(rec.get("last")) if _ran(rec) else None,
		            "task": None if e["mode"] == "questions" else task, "post": task if e["mode"] == "questions" else None,
		            "next": nxt, "due": due, "why": why, "last_attempt": _num(rec.get("last_attempt", rec.get("last"))),
		            "error": rec.get("error"), "error_category": rec.get("error_category"),
		            "failure_count": _num(rec.get("failure_count", rec.get("failures"))) or 0,
		            "failures": _num(rec.get("failure_count", rec.get("failures"))) or 0, "next_retry": retry})
	return out


def _when(ts, now):
	"""Return a short local time text for epoch TS ("now" when it is not later than NOW)."""
	if ts is None:
		return "-"
	return "now" if ts <= now else timefmt.format_local(ts, "%Y-%m-%d %H:%M")


def status_lines(now=None):
	"""Return the lines for `status`: empty when nothing is configured."""
	try:
		now = time.time() if now is None else now
		return ["recurring %s: %s, last %s, next %s%s" % (r["id"], r["state"], _when(r["last"], now) if r["last"] else "never",
		        _when(r["next"], now), " (%s)" % r["why"] if r["why"] not in ("due", "not due", "off") else "") +
		        (" (%s failures, last attempt %s: %s)" % (r["failure_count"], timefmt.format_local(r["last_attempt"]), r["error"]) if r["error"] else "") for r in describe(now)]
	except Exception:
		return []


USAGE = "usage: master.py recurring [list] | recurring today | recurring dry-run [ID] | recurring run ID"


def cli(args, out=print):
	"""`master.py recurring [list | today | dry-run [ID] | run ID]`; return the exit code. `run` is master-only and adds the task of the entry
	now (unless its previous task is still open)."""
	sub = args[0] if args else "list"
	rest = args[1:]
	now = time.time()
	entries, warnings = settings()
	for w in warnings:
		out("WARNING: " + w)
	if sub == "list" and not rest:
		rows = describe(now)
		crons = {e["id"]: e["cron"] for e in entries if "cron" in e}
		if not rows:
			out("no recurring entries (config task_loop.recurring; built-in presets: %s)" % ", ".join(sorted(PRESETS)))
		for r in rows:
			out("%-22s %-3s last %-16s next %-16s %s" % (r["id"], r["state"], _when(r["last"], now) if r["last"] else "never",
			                                               _when(r["next"], now), "T%d open" % r["task"] if r["task"] else
			                                               "nudge #%d unread" % r["post"] if r.get("post") else ""))
			if r["id"] in crons:
				out("  cron: " + crons[r["id"]])
			if r["error"]:
				out("  %s failures, last attempt %s: %s" % (r["failure_count"], timefmt.format_local(r["last_attempt"]), r["error"]))
		return 0
	if sub == "today" and not rest:
		from smk.upkeep import recurring_day
		for line in recurring_day.lines(recurring_day.today(SimpleNamespace(**globals()), now)):
			out(line)
		return 0
	if sub == "dry-run" and len(rest) <= 1:
		shown = False
		described = {r["id"]: r for r in describe(now)}
		for e in entries:
			if rest and e["id"] != rest[0]:
				continue
			shown = True
			r = described[e["id"]]
			due, why, nxt = r["due"], r["why"], r["next"]
			if e["mode"] == "questions":
				from smk.ledger import question_review as question_review_module
				question_review = for_master(question_review_module, M._submod)
				rows, total = question_review.candidates(now, e["min_age_hours"], e["stale_days"])
				out("%s: %s (next %s)" % (e["id"], "would post a nudge now" if due and rows else "would post nothing: " + (
				    why if not due else "no open question older than %g h" % e["min_age_hours"]), _when(nxt, now)))
				if rows:
					out("  text: " + question_review.compose(rows, total, e["min_age_hours"]).replace("\n", "\n        "))
				continue
			title, text = compose(e, now)
			out("%s: %s (next %s)" % (e["id"], "would add a task now" if due else "would add nothing: " + why, _when(nxt, now)))
			out("  project: %s" % (e.get("project") or "(default)"))
			out("  title: " + title)
			out("  text: " + text.replace("\n", "\n        "))
		if not shown:
			out("no such recurring entry: %s" % rest[0] if rest else "no recurring entries")
			return 1 if rest else 0
		return 0
	if sub == "run" and len(rest) == 1:
		if rest[0] not in [e["id"] for e in entries]:
			out("no such recurring entry: " + rest[0])
			return 1
		owner = M.master_blocks(M.session_pid())
		if owner:
			out("BLOCKED (master lock): recurring run is master-only. Master is %s." % owner)
			return 1
		with M.lease(os.path.join(M.STATE, "recurring-nudges.lease"), 30, "recurring", timeout=10):
			lines, _ = run_due(now, only=rest[0], force=True)
		for line in lines or ["nothing added: its previous task or nudge is still open or unread, or the entry is off"]:
			out(line)
		return int(any(line.startswith("WARNING: recurring ") for line in lines))
	sys.stderr.write(USAGE + "\n")
	return 2
