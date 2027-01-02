"""Periodic maintenance of the kit's own state (session-master kit submodule, lazy-loaded by master.py).

A fail-safe for what a hook or a hand-started command normally does. The master's task loop calls `loop_step` every round; it runs
the parts at most once per interval, and once in the first round after a new master claim. `master.py maintenance [--dry-run]
[--part NAME[,NAME]]` runs the same parts by hand.

Parts, in this order: hooks (missing hook heartbeats), agents (inactive jobs), archive (old inbox posts, statistics and
registry entries go to archive files), logs, temp, stale (maintenance_files.py) and health (ledger, databases, state folder, disk
space: warnings only; search indexes: maintenance_indexes.py rebuilds a damaged one and starts a dead watcher again). Every part is `part_NAME(conf, dry, now) -> (actions, warnings)`: two lists of one-line texts. DRY changes nothing
and the actions say what would be done. A part that fails becomes one warning, the other parts still run.

Config (project config file):
  "maintenance": {"enabled": true, "interval_hours": 24, "parts": {"hooks": true, "agents": true, "archive": true, "logs": true, "temp": true,
                  "stale": true, "health": true}, "archive_days": 30, "log_max_mb": 5, "log_keep": 3, "temp_days": 2, "state_days": 30,
                  "disk_min_gb": 10}
  enabled=false switches off the periodic run and the hook warning of `status` and `claim` (the command still works).
Python standard library only."""
import contextlib
import glob
import os
import re
import shutil
import sys
import tempfile
import time
from smk.base.binding import for_master
from smk.ledger import access
from smk.base import signals, suspension, timefmt
from smk.base.errors import KitError
from smk.project import folders

M = globals().get("M")	# injected by master._submod()

PARTS = ("hooks", "agents", "archive", "logs", "temp", "stale", "health")
FILE_PARTS = ("logs", "temp", "stale")	# implemented in maintenance_files.py
DEFAULTS = {"interval_hours": 24.0, "archive_days": 30.0, "log_max_mb": 5.0, "log_keep": 3, "temp_days": 2.0, "state_days": 30.0,
            "disk_min_gb": 10.0}
MINIMUM = {"interval_hours": 0.1, "archive_days": 1, "log_max_mb": 0.01, "log_keep": 0, "temp_days": 0.1, "state_days": 1, "disk_min_gb": 0}
WARN_REPEAT_S = 7 * 86400	# an unchanged warning is posted again after this time
BEAT_MARGIN_S = 120	# calls this soon after a heartbeat or a kit update prove nothing (a heartbeat is refreshed once per minute)
SILENT_CALLS = 5	# so many hook calls without a heartbeat ...
SILENT_SPAN_S = 300	# ... spread over at least this time mean that the hooks do not run
DB_CHECK_S = 5.0	# time limit of the check of one database
USAGE = "usage: master.py maintenance [--dry-run] [--part NAME[,NAME]]  (parts: %s)\n" % ", ".join(PARTS)


def settings():
	"""Return the "maintenance" config block merged with the defaults (a missing or invalid value falls back to its default)."""
	raw = M.CONFIG.get("maintenance")
	raw = raw if isinstance(raw, dict) else {}
	parts = raw.get("parts") if isinstance(raw.get("parts"), dict) else {}
	out = {"enabled": raw.get("enabled") is not False, "parts": {p: parts.get(p) is not False for p in PARTS}}
	for key, default in DEFAULTS.items():
		val = raw.get(key)
		good = isinstance(val, (int, float)) and not isinstance(val, bool) and MINIMUM[key] <= val < float("inf")
		out[key] = type(default)(val) if good else default
	return out


# ---- part: hooks ----

def _kit_changed():
	"""Return the epoch of the last change of the installed kit (its hooks run the new code from then on)."""
	times = [0.0]
	for name in ("VERSION", "master.py"):
		try:
			st = os.stat(os.path.join(M.KIT_DIR, name))
			times += [st.st_mtime, st.st_ctime]
		except OSError:
			pass
	return max(times)


def hook_warning():
	"""Return the warning text when the live master session made hook calls but its prompt and post hooks left no heartbeat, else None.

	The provider reads the calls from the host's transcript (Provider.hook_calls_since); without that knowledge, without configured
	hooks or without calls since the last heartbeat or kit update there is no warning."""
	lock = M.read_lock() or {}
	prov, sid = M.P.get_provider(lock.get("provider")), lock.get("session_id")
	if not prov or not sid or M.owner_state(lock) != "alive":
		return None
	try:
		beat = os.path.getmtime(M.hook_beat_path(sid))
	except OSError:
		beat = None
	calls = prov.hook_calls_since(M.PROJECT, str(sid), max(beat or 0.0, _kit_changed()) + BEAT_MARGIN_S)
	if not calls or len(calls) < SILENT_CALLS or calls[-1] - calls[0] < SILENT_SPAN_S:
		return None
	last = timefmt.format_local(beat, "%Y-%m-%d %H:%M") if beat else "never"
	return ("hooks of the master session do not run: %d call(s) without a hook heartbeat (last heartbeat: %s); check the hook commands in "
	        "%s, then restart the session" % (len(calls), last, prov.HOOKS_FILE))


def hook_warning_line():
	"""Print the hook warning for `status` and `claim` (it must be visible when no hook runs); never raises."""
	try:
		conf = settings()
		text = hook_warning() if conf["enabled"] and conf["parts"]["hooks"] else None
	except Exception:
		return
	if text:
		print("WARNING: " + text)


def _master_model_key(lock, config=None):
	"""Return the warning state key for the lock holder when model checks are enabled."""
	raw = (M.CONFIG if config is None else config).get("task_loop")
	if not lock or (isinstance(raw, dict) and raw.get("master_model_check") is False):
		return None
	sid = lock.get("thread_id") or lock.get("session_id")
	provider = lock.get("provider")
	if isinstance(provider, str) and provider and isinstance(sid, str) and sid and sid == os.path.basename(sid):
		return provider, sid
	return None


def master_model_warning(lock):
	"""Return the last delivered model warning of the lock holder."""
	key = _master_model_key(lock)
	if not key:
		return None
	path = os.path.join(M.STATE, "master-model.json")
	_, state, _ = M.P.PC.state_files().load_json(path, dict)
	entry = (state or {}).get(":".join(key))
	return entry.get("warning") if isinstance(entry, dict) else None


def _master_model_observation(provider, sid, config):
	"""Return the latest observed model, its tier and any warning for the exact main session."""
	prov = M.P.get_provider(provider)
	try:
		transcript = prov.request_transcript(M.PROJECT, sid) if prov else None
	except OSError:
		transcript = None
	model = M.P.last_model(transcript[0], main_only=True, fmt=transcript[1]) if transcript else ""
	if not model:
		return model, None, None
	tiers = M.P.model_tiers(config, M.P.saved_settings(M.STATE, config))
	choices = tiers.get(provider, {})
	expected = list(dict.fromkeys(choices[t] for t in ("top", "deep") if choices.get(t) and choices[t].lower() != "auto"))
	if not expected:
		return model, None, None
	# The longest configured alias wins; a shared premium/cheaper alias is still a valid master model.
	name = model.lower().replace("_", "-")
	aliases = {t: value.lower().replace("_", "-") for t, value in choices.items() if value}
	tier = max((t for t in ("top", "deep", "mid", "light") if aliases.get(t) and aliases[t] in name),
	           key=lambda t: len(aliases[t]), default=None)
	if tier in ("top", "deep"):
		return model, tier, None
	if tier is None:
		family = M.P.family_tier(model)
		if not family and model.lower() not in (m.lower() for m in M.P.known_models(provider, config)):
			return model, None, None
		if family in ("mid", "light"):
			tier = family
	switch = ("Use %s to switch models." % prov.MODEL_SWITCH_COMMAND if prov.MODEL_SWITCH_COMMAND
	          else "Switch models in the provider's model selector.")
	label = " (%s tier)" % tier if tier else ""
	line = "Master is using %s%s. Expected a top or deep model (%s). %s" % (model, label, " or ".join(expected), switch)
	return model, tier, " ".join(line.split())


def current_master_model_warning(lock, config):
	"""Read the warning for a verified master lock without consulting or changing inbox delivery state."""
	identity = _master_model_key(lock, config)
	return _master_model_observation(*identity, config)[2] if identity else None


def master_model_warning_line(lock):
	"""Print the current model warning for a verified live master."""
	warning = current_master_model_warning(lock, M.CONFIG)
	if warning:
		print("WARNING: " + warning)


def master_model_step(lock, post):
	"""Check the live lock holder each task-loop tick and post once per observed run on a non-premium model."""
	identity = _master_model_key(lock)
	if not identity:
		return
	model, tier, warning = _master_model_observation(*identity, M.CONFIG)
	path = os.path.join(M.STATE, "master-model.json")
	state = M._read_state_json(path, dict)
	key = ":".join(identity)
	prior = state.get(key)
	prior = prior if isinstance(prior, dict) else {}
	if tier in ("top", "deep"):
		entry = {}
	elif warning:
		entry = {"model": model, "warning": warning}
	else:
		entry = {"model": prior["model"]} if prior.get("model") else {}
	if entry == prior:
		return
	if warning and model != prior.get("model") and not post("task loop warning: " + warning, lock["fence_token"]):
		return
	if entry:
		state[key] = entry
	else:
		state.pop(key)
	M._write_state_json(path, state)


def part_hooks(conf, dry, now):
	"""Warn when the hooks of the master session are silent; remove expired heartbeat files and tier reminder records."""
	from smk.session import tier_notice
	text = hook_warning()
	old = []
	for path in glob.glob(os.path.join(glob.escape(os.path.dirname(M.hook_beat_path(""))), "*")):
		try:
			if os.path.isfile(path) and not os.path.islink(path) and now - os.path.getmtime(path) > conf["state_days"] * 86400:
				if not dry:
					os.remove(path)
				old.append(path)
		except OSError:
			pass
	actions = ["%s %d old hook heartbeat file(s)" % ("would remove" if dry else "removed", len(old))] if old else []
	count = tier_notice.sweep(M.STATE, now - conf["state_days"] * 86400, dry)
	if count:
		actions.append("%s %d old tier reminder record(s)" % ("would remove" if dry else "removed", count))
	return actions, [text] if text else []


def part_agents(conf, dry, now):
	"""Repair status paths and retire inactive jobs without deleting their folders."""
	from smk.upkeep import agent_completion
	return agent_completion.run(M, dry, now)


# ---- part: archive ----

def part_archive(conf, dry, now):
	"""Close proven agent reports and archive old inbox posts, statistics rows and finished registry entries.

	The ledger and the status and brief files are project documents: `archive-state` moves them by hand. The inbox waits while a post
	is unread, because archiving renumbers the posts and the master may be about to acknowledge by number."""
	from smk.upkeep import archiver
	A, days = for_master(archiver, M._submod), conf["archive_days"]
	posts, cursor = M.read_inbox(dry_run=dry)
	targets = ("stats", "procs") if cursor < len(posts) else ("inbox", "stats", "procs")
	labels = {"inbox": "inbox post(s)", "stats": "statistics row(s)", "procs": "registry entries"}
	res = A.archive_state(days, targets, dry_run=dry, close_statuses=True, results_now=now)
	closed, warnings = res["procs"]["closed_statuses"], res["procs"]["warnings"]
	actions = ["%s %d finished status file(s)" % ("would close" if dry else "closed", closed)] if closed else []
	actions.extend("%s %d %s" % ("would archive" if dry else "archived", res[t]["archived"], labels[t]) for t in targets if res[t]["archived"])
	if res["expired_results"]:
		actions.append("%s %d expired job result(s)" % ("would remove" if dry else "removed", res["expired_results"]))
	due = A.archive_state(days, ("ledger", "files"), dry_run=True)
	items, files = due["ledger"]["archived_items"], due["files"]["archived"]
	if not items and not files:
		return actions, warnings
	warnings.append("%d closed ledger item(s) and %d finished status or brief file(s) are older than %g days; by hand: "
	                "master.py archive-state --older-than %g --only ledger,files" % (items, files, days, days))
	return actions, warnings


# ---- part: health ----

def databases():
	"""Return the paths of the kit's SQLite databases: state folder, plugin folders, index folder of every project (agent copies are not
	searched)."""
	projects = getattr(M, "PROJECTS", None)
	indexes = [projects.index(k) for k in projects.rows] if projects else [folders.index_folder(M.PROJECT, M.STATE)]
	places = [glob.escape(M.STATE), os.path.join(glob.escape(os.path.join(M.STATE, "plugins")), "*"), *map(glob.escape, indexes)]
	found = [p for d in places for ext in ("db", "sqlite", "sqlite3") for p in glob.glob(os.path.join(d, "*." + ext))]
	return sorted({os.path.realpath(p) for p in found if os.path.isfile(p)})


def _quick_check(uri, limit):
	"""Run PRAGMA quick_check on the read-only database URI for at most LIMIT seconds; return (state, text), see check_database."""
	import sqlite3
	end = time.monotonic() + limit
	try:
		conn = sqlite3.connect(uri, uri=True, timeout=1.0)
		try:
			conn.set_progress_handler(lambda: time.monotonic() > end, 10000)
			row = conn.execute("PRAGMA quick_check(1)").fetchone()
		finally:
			conn.close()
	except sqlite3.OperationalError as ex:	# not readable now: says nothing about the content
		return "unknown" if re.search("interrupted|locked|busy", str(ex)) else "error", str(ex)
	except sqlite3.DatabaseError as ex:
		return "damaged", str(ex)
	return ("ok", "") if row and row[0] == "ok" else ("damaged", str(row[0] if row else "no answer").splitlines()[-1])


def check_database(path, dry=False, limit=DB_CHECK_S):
	"""Check the SQLite file PATH; return (state, text): "ok", "damaged", "error" (cannot be opened) or "unknown" (busy, or not done in LIMIT s).

	No file is created next to a database that has no write-ahead log."""
	uri = M.P.sqlite_ro_uri(path)
	if not os.path.exists(path + "-wal"):
		res = _quick_check(uri + "&immutable=1", limit)
		if res[0] in ("ok", "unknown"):
			return res	# an error can also come from a writer that started meanwhile: checked again below
	elif dry:
		# Some SQLite builds retain an empty WAL and rewrite its shared index even in read-only mode.
		try:
			if not os.path.getsize(path + "-wal"):
				return _quick_check(uri + "&immutable=1", limit)
		except OSError:
			return "unknown", ""
		if not os.path.exists(path + "-shm"):
			return "unknown", ""	# a left-over log: opening the database would create its index file
	return _quick_check(uri if not dry or os.path.exists(path + "-wal") else uri + "&immutable=1", limit)


def part_health(conf, dry, now):
	"""Check ledger, databases, state folder, disk space and tier models. Repair the search indexes and their watcher."""
	settings = M.P.saved_settings(M.STATE, M.CONFIG)
	M.P.model_tier_efforts(M.CONFIG, settings)
	actions, warnings = [], list(M.P.tier_model_warnings(M.CONFIG, settings))
	L = access.current(M._submod)
	ledger_ok = False
	try:
		bad = L.ledger_damaged_lines()
		ledger_ok = not bad
		if bad:
			warnings.append("ledger %s has %d damaged line(s), first at line %d. Restore the ledger before writing." %
			                (L.ledger_path(), len(bad), bad[0]))
	except KitError as ex:
		warnings.append("ledger %s failed validation (%s)" % (L.ledger_path(), ex))
	except OSError as ex:
		warnings.append("ledger %s cannot be read (%s); check its permissions" % (L.ledger_path(), ex.strerror or ex))
	from smk.upkeep import maintenance_indexes
	X = for_master(maintenance_indexes, M._submod)
	for path in databases():
		state, err = check_database(path, dry) if path not in X.search_indexes() else ("", "")
		if state in ("damaged", "error"):
			warnings.append("database %s fails its check (%s); restore it from a backup, or move it away so that the kit creates a new one" % (path, err))
	try:
		if not dry:
			tempfile.TemporaryFile(dir=M.STATE).close()
		elif not os.access(M.STATE, os.W_OK):
			raise PermissionError(13, "Permission denied")
	except OSError as ex:
		warnings.append("state folder %s is not writable (%s); check its permissions and the disk" % (M.STATE, ex.strerror or ex))
	seen = set()
	for folder in (M.STATE, M.PROJECT):
		try:
			dev, free = os.stat(folder).st_dev, shutil.disk_usage(folder).free / 1024.0 ** 3
		except OSError:
			continue
		if dev not in seen and free < conf["disk_min_gb"]:
			warnings.append("only %.1f GB free on the disk of %s (limit %g GB); free some space" % (free, folder, conf["disk_min_gb"]))
		seen.add(dev)
	for what, func in (("search index check", X.check_indexes), ("index watcher check", X.check_watcher)):
		try:
			done, found = func(dry)
			actions += done
			warnings += found
		except Exception as ex:	# the warnings above stay
			warnings.append("%s failed: %s" % (what, " ".join(str(ex).split()) or type(ex).__name__))
	if ledger_ok:
		from smk.usage import model_feedback
		actions += for_master(model_feedback, M._submod).maintain(dry, now)
		try:
			from smk.upkeep import findings
			warnings += [line for line in [findings.open_line()] if line]
		except Exception as ex:	# the warnings above stay
			warnings.append("findings check failed: %s" % (" ".join(str(ex).split()) or type(ex).__name__))
	return actions, warnings


# ---- core ----

def _part_function(name):
	"""Return the function of part NAME, or None when its module is not installed."""
	if name not in FILE_PARTS:
		return globals()["part_" + name]
	if not os.path.isfile(os.path.join(M.KIT_DIR, "maintenance_files.py")):
		return None
	# The installed file is optional and may supply its own handlers.
	return getattr(M._submod("maintenance_files"), "part_" + name, None)


def run_parts(names, conf, dry, now):
	"""Run the parts NAMES in the fixed order; return [(part, actions, warnings)]. A part that raises gives one warning."""
	out = []
	for name in PARTS:
		if not dry and suspension.active():
			break
		if name not in names:
			continue
		try:
			func = _part_function(name)
			if func is None:
				continue
			actions, warnings = func(conf, dry, now)
			out.append((name, list(actions), list(warnings)))
		except (Exception, SystemExit) as ex:	# archive_state exits when the master check fails
			out.append((name, [], ["part %s failed: %s" % (name, " ".join(str(ex).split()) or type(ex).__name__)]))
	return out


def _warn_key(text):
	"""Identity of a warning: its text without the counts, dates and sizes that change from run to run (digits in paths stay)."""
	return " ".join(w if "/" in w or "\\" in w else re.sub(r"\d+(?:\.\d+)?", "N", w) for w in text.split())


def _state_path():
	"""Return the path of the maintenance state file (last run, its master fence, warnings already posted)."""
	return os.path.join(M.STATE, "maintenance.json")


def _num(val):
	"""Return VAL when it is a number, else 0."""
	return val if isinstance(val, (int, float)) and not isinstance(val, bool) else 0


_LOOP_SEEN = []	# set once this process has noted its task loop start


def _facts_step(now):
	"""The task loop's part of the ledger facts: note the start of this loop, then collect (smk.upkeep.facts)."""
	try:
		from smk.upkeep import facts
		lock = M.read_lock() or {}
		if not _LOOP_SEEN:
			_LOOP_SEEN.append(True)
			facts.note(M.STATE, facts.RESTARTS, {"what": "task-loop", "pid": os.getpid(), "fence": lock.get("fence_token"),
			                                     "kit": M.kit_version()})
		access.current(M._submod)
		facts.loop_step(M.STATE, lock, now)
	except (Exception, SystemExit) as ex:	# never stops the round
		print("facts: not collected (%s)" % (" ".join(str(ex).split()) or type(ex).__name__), file=sys.stderr)


def _keywords_step(now):
	"""The task loop's part of the Keywords lines of the documents (smk.search.doc_keywords); a failure never stops the round."""
	try:
		from smk import project
		from smk.search import doc_keywords
		doc_keywords.loop_step(project.current, M.STATE, access.current(M._submod),
		                       lambda text, key: M.post("keywords", text, quiet=True, project_id=key), now)
	except (Exception, SystemExit) as ex:
		print("keywords: not checked (%s)" % (" ".join(str(ex).split()) or type(ex).__name__), file=sys.stderr)


_TUNE_FAILED = [0.0]	# time of the last failed recompute of this process: the ledger is not parsed again every round
TUNE_RETRY_S = 3600


def _tuning_step(now):
	"""The task loop's part of the recommended limits and cache lifetimes: without it only a prompt computes them, so a quiet day is
	left out. Same switch and age check as the prompt hook (context_tuning.retune_if_stale); a failure never stops the round."""
	if 0 <= now - _TUNE_FAILED[0] < TUNE_RETRY_S:
		return
	try:
		from smk.usage import context_tuning
		for_master(context_tuning, M._submod).retune_if_stale(M.STATE, M.CONFIG, M.P, now=now)
	except (Exception, SystemExit) as ex:
		_TUNE_FAILED[0] = now
		print("recommendations: not computed (%s)" % (" ".join(str(ex).split()) or type(ex).__name__), file=sys.stderr)


def _close_idle_step(now):
	"""Once a day close the questions which are finished; return a line naming them, or None. A failure never stops the round."""
	try:
		path = _state_path() + ".close-idle"
		if 0 <= now - _num(M._read_state_json(path, dict).get("last")) < 86400:
			return None
		M._write_state_json(path, {"last": now})
		closed = access.current(M._submod).q_close_idle(now)
	except Exception as ex:
		return f"close-idle failed: {ex}"
	return "closed without a message: " + ", ".join(f"Q{n}" for n in closed) if closed else None


_COMPRESS = ("import sys\n"
             "sys.path.insert(0, sys.argv[1])\n"
             "import master\n"
             "from smk.cli import compression\n"
             "compression.main()\n")


_COMPRESS_FAILED = [0.0]	# time of the last failed start in this process: one message a day


def _compression_step(now):
	"""Start the daily compression of old work files (smk/cli/compression.py, macOS only) when its hour has come. It checks its settings itself.
	The time of its log tells when it ran last. A failure never stops the round."""
	block = M.CONFIG.get("compression")
	block = block if isinstance(block, dict) else {}
	if M.P.PC.platform_name() != "darwin" or getattr(sys, "kit_test_sandbox", False) or block.get("enabled") is False or 0 <= now - _COMPRESS_FAILED[0] < 86400:
		return
	at = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(block.get("at")))
	year, month, day = time.localtime(now)[:3]
	hour, minute = map(int, at.groups()) if at else (3, 0)
	today, yesterday = (time.mktime((year, month, d, hour, minute, 0, 0, 0, -1)) for d in (day, day - 1))
	path = os.path.join(os.path.realpath(M.STATE), "compression.log")
	try:
		if os.path.lexists(path) and (today if today <= now else yesterday) <= os.lstat(path).st_mtime <= now:
			return
		with M.P.PC.protected_append(path) as log:
			os.utime(log.fileno(), (now, now))
			M.P.PC.spawn_detached([sys.executable, "-I", "-B", "-c", _COMPRESS, M.KIT_DIR], log,
			                      env=dict(os.environ, SESSION_MASTER_DIR=M.STATE, SESSION_MASTER_PROJECT_DIR=M.PROJECT))
	except Exception as ex:
		_COMPRESS_FAILED[0] = now
		with contextlib.suppress(Exception):
			M.post("maintenance", "compression of old work files: not started (%s)" % ex, quiet=True)


def loop_step(now=None):
	"""One round of the master's task loop: run the enabled parts when the interval is over or the master fence is new.

	Return one summary line, or None when nothing was done and no warning is new (an unchanged warning counts as new again after 7 days).
	The state is written before the work, so a crash or a slow part is not repeated every round; OSError when it cannot be written."""
	if suspension.active():
		return []
	from smk.upkeep import doc_consolidate
	now = time.time() if now is None else now
	signals.emit("loop_tick", now=now)
	if suspension.active():
		return []
	doc_consolidate.loop_step(now)
	if suspension.active():
		return []
	try:
		from smk.session import services
		services.loop_step(now)	# restart a dead service of the master (back-off, inbox post)
	except Exception:
		pass
	for step in (_facts_step, _keywords_step, _tuning_step):
		if suspension.active():
			return []
		step(now)
	if suspension.active():
		return []
	closed = _close_idle_step(now)
	conf = settings()
	if not conf["enabled"] or suspension.active():
		return closed
	_compression_step(now)
	if suspension.active():
		return closed
	fence = M.current_fence_token()
	state = M._read_state_json(_state_path(), dict)
	if state.get("fence") == fence and 0 <= now - _num(state.get("last")) < conf["interval_hours"] * 3600:
		return closed
	warned = state.get("warned") if isinstance(state.get("warned"), dict) else {}
	if suspension.active():
		return closed
	M._write_state_json(_state_path(), {"last": now, "fence": fence, "warned": warned})
	res = run_parts([p for p in PARTS if conf["parts"][p]], conf, False, now)
	actions = [a for _, acts, _ in res for a in acts]
	fresh, keep = [], {}
	for text in (w for _, _, warns in res for w in warns):
		key = _warn_key(text)
		if not 0 <= now - _num(warned.get(key)) < WARN_REPEAT_S:
			fresh.append(text)
			keep[key] = now
		else:
			keep.setdefault(key, warned[key])
	if suspension.active():
		return closed
	M._write_state_json(_state_path(), {"last": now, "fence": fence, "warned": keep})
	if not actions and not fresh:
		return closed
	return (closed + " | " if closed else "") + "maintenance: " + " | ".join((["; ".join(actions)] if actions else []) + ["WARNING: " + w for w in fresh])


def cli(args, out=print):
	"""`master.py maintenance [--dry-run] [--part NAME[,NAME]]`; return the exit code. A real run is master-only.

	Without --part the parts enabled in the config run. Every action and warning is printed; the schedule of the task loop stays."""
	dry = "--dry-run" in args
	rest = [a for a in args if a != "--dry-run"]
	conf = settings()
	names = [p for p in PARTS if conf["parts"][p]]
	if rest[:1] == ["--part"] and len(rest) == 2:
		names, rest = [n.strip() for n in rest[1].split(",")], []
	if rest or not set(names) <= set(PARTS):
		sys.stderr.write(USAGE)
		return 2
	if not dry:
		owner = M.master_blocks(M.session_pid())
		if owner:
			out("BLOCKED (master lock): maintenance is master-only. Master is %s." % owner)
			return 1
	made, folders.MAKE = folders.MAKE, not dry	# a dry run makes no .smk folder in any project
	try:
		for name, actions, warnings in run_parts(names, conf, dry, time.time()):
			for line in actions + ["WARNING: " + w for w in warnings] or ["nothing to do"]:
				out("%-8s %s" % (name, line))
	finally:
		folders.MAKE = made
	if dry:
		out("dry run: nothing changed")
	return 0
