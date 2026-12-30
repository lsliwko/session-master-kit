"""Search indexes in the periodic maintenance (session-master kit submodule, used by the part `health` of maintenance.py).

check_indexes rebuilds a damaged code or docs index: both are derived from the project's files, so nothing is lost. The damaged file is
moved to `<index>.damaged`, the normal `index` command builds a new one, and the old file is deleted only after the new one passed the
check. check_watcher starts index-watch.py again when the project uses it and it died or got stuck.
Both return (actions, warnings) like a maintenance part; DRY changes nothing. Python standard library only."""
import json
import os
import re
import subprocess
import sys
import time

from smk.base.binding import for_master
from smk.project import folders
from smk.search import paths

M = globals().get("M")	# injected by master._submod()

ASIDE = ".damaged"	# suffix of a damaged index that was moved aside
SUFFIXES = ("-wal", "-shm", "")	# the log moves first: a new database must never find the log of the old one
REBUILD_S = 240	# time limit of one rebuild (the task loop counts as hung after 600 s without a heartbeat)
VERIFY_S = 60.0	# time limit of the check of a rebuilt index
STUCK_S = 3600	# a watcher round ends after 20 minutes at the latest (two index commands, 10 minutes each)


# ---- damaged indexes ----

def search_indexes():
	"""Return {real path: (script, path)} of the code and docs index, resolved like code-search.py and doc-search.py do."""
	rag = folders.index_folder(M.PROJECT, M.STATE)
	files = paths.indexes(M.PROJECT, M.CONFIG, rag)
	return {os.path.realpath(path): (kind + "-search.py", path) for kind, path in files.items()}


def _meta(path, dry=False):
	"""Return the `meta` rows {key: value} of the index PATH, or {} when they cannot be read."""
	import sqlite3
	wal = path + "-wal"
	try:
		# A dry read of an empty WAL must not update the shared index.
		has_log = os.path.exists(wal) and (not dry or os.path.getsize(wal))
	except OSError:
		return {}
	uri = M.P.sqlite_ro_uri(path) + ("" if has_log else "&immutable=1")
	try:
		conn = sqlite3.connect(uri, uri=True, timeout=1.0)
		try:
			return dict(conn.execute("SELECT k, v FROM meta"))
		finally:
			conn.close()
	except (sqlite3.Error, ValueError):
		return {}


def _not_ours(path, link, script, dry=False):
	"""Return why the damaged index PATH must not be replaced, or None when it provably belongs to this project."""
	if os.path.islink(link):
		return "it is a symbolic link"
	meta = _meta(path, dry)
	root = meta.get("root")
	if root and script == "code-search.py" and "config" not in meta:	# code-search.py always stores its settings
		return "it was built by another tool"
	if root:
		same = os.path.normcase(os.path.realpath(str(root))) == os.path.normcase(os.path.realpath(M.PROJECT))
		return None if same else "it belongs to %s" % root
	own = tuple(os.path.join(os.path.realpath(p), "") for p in (M.STATE, folders.shared_database_folder(M.PROJECT, M.STATE)))
	return None if path.startswith(own) else "its project cannot be read and it is outside the state folder"


def _in_use(path):
	"""True while another process writes to the database PATH (it must not be moved then)."""
	import sqlite3
	try:
		conn = sqlite3.connect(M.P.sqlite_ro_uri(path)[:-2] + "rw", uri=True, timeout=1.0, isolation_level=None)
		try:
			conn.execute("BEGIN IMMEDIATE")
			conn.execute("ROLLBACK")
		finally:
			conn.close()
	except sqlite3.DatabaseError as ex:
		return bool(re.search("locked|busy", str(ex)))
	return False


def _move_aside(path):
	"""Move the index PATH with its log files to `PATH.damaged` (replaces an older damaged copy); OSError when a file cannot be moved."""
	moved = []
	try:
		for ext in SUFFIXES:
			if os.path.exists(path + ext):
				M.P.PC.replace_atomic(path + ext, path + ASIDE + ext)
				moved.append(ext)
			elif os.path.exists(path + ASIDE + ext):
				os.remove(path + ASIDE + ext)
	except OSError:
		for ext in moved:
			M.P.PC.replace_atomic(path + ASIDE + ext, path + ext)
		raise


def _remove_aside(path):
	"""Delete the damaged copy of the index PATH; True when it is gone (a file in use stays until the next run)."""
	for ext in SUFFIXES:
		try:
			os.remove(path + ASIDE + ext)
		except OSError:
			pass
	return not os.path.exists(path + ASIDE)


def _index_command(script, globs):
	"""Run the normal `index` command of SCRIPT (again while another process holds the database); return an error text or None."""
	cmd = [sys.executable, "-I", os.path.join(M.KIT_DIR, script), "index"] + [a for g in globs for a in ("--glob", g)]
	env = dict(os.environ, SMK_SEARCH_NO_METRICS="1", SESSION_MASTER_PROJECT_DIR=M.PROJECT)
	end = time.monotonic() + REBUILD_S
	while True:
		try:
			r = subprocess.run(cmd, cwd=M.PROJECT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
			                   timeout=max(1.0, end - time.monotonic()), **M.P.PC.text_kwargs())
		except subprocess.TimeoutExpired:
			return "not finished after %s" % M.P.PC.format_seconds(REBUILD_S)
		except OSError as ex:
			return str(ex)
		if r.returncode == 0:
			return None
		if "locked" not in r.stderr or time.monotonic() > end:
			return "exit %d: %s" % (r.returncode, " ".join(r.stderr.split())[-200:])
		time.sleep(1)


def _rebuild(path, script, move):
	"""Build the index PATH again, after moving the damaged file aside when MOVE is set; return an error text or None."""
	globs = []
	if script == "doc-search.py":	# the globs of an explicit index run are stored only in the index
		try:
			globs = [str(g) for g in json.loads(_meta(path if move else path + ASIDE).get("globs") or "[]")]
		except (ValueError, TypeError):
			pass
	if move:
		try:
			_move_aside(path)
		except OSError as ex:
			return "it cannot be moved aside: %s" % (ex.strerror or ex)
	err = _index_command(script, globs)
	from smk.upkeep import maintenance
	state = for_master(maintenance, M._submod).check_database(path, False, VERIFY_S)[0] if os.path.isfile(path) else "missing"
	if state == "ok" and "last_index" in _meta(path):	# also when another process built it meanwhile
		_remove_aside(path)
		return None
	return err or "the new index is %s" % {"ok": "incomplete", "unknown": "not checked in time"}.get(state, state)


def check_indexes(dry):
	"""Check the code and docs index; rebuild a damaged one, or one whose last rebuild did not finish."""
	actions, warnings = [], []
	for path, (script, link) in sorted(search_indexes().items()):
		left = os.path.isfile(path + ASIDE)
		if os.path.isfile(path):
			from smk.upkeep import maintenance
			state, text = for_master(maintenance, M._submod).check_database(path, dry, *([VERIFY_S] if left else []))
		else:
			state, text = "missing", "its last rebuild failed"
		if state == "error":
			warnings.append("search index %s cannot be checked (%s); check its permissions" % (path, text))
		if state in ("error", "unknown") or (state != "damaged" and not left):
			continue
		if state == "ok" and "last_index" in _meta(path, dry):
			if dry or _remove_aside(path):
				actions.append("%s the old damaged copy of the search index %s" % ("would remove" if dry else "removed", path))
			continue
		why = _not_ours(path, link, script, dry) if state == "damaged" else None
		if why:
			warnings.append("search index %s fails its check (%s) and is not rebuilt: %s" % (path, text, why))
			continue
		text = text or "its last rebuild did not finish"
		if dry:
			actions.append("would rebuild the search index %s (%s)" % (path, text))
			continue
		if state == "damaged" and _in_use(path):
			continue
		err = _rebuild(path, script, state == "damaged")
		if err is None:
			actions.append("rebuilt the search index %s (%s)" % (path, text))
		else:
			old = path + ASIDE if os.path.exists(path + ASIDE) else path
			warnings.append("search index %s was damaged (%s) and its rebuild failed (%s); the old file is %s; by hand: python3 -I %s index"
			                % (path, text, err, old, os.path.join(M.KIT_DIR, script)))
	return actions, warnings


# ---- index watcher ----

def _watcher_state(rec, script):
	"""Use the same identity policy as the watcher command."""
	from smk.session import identity
	return "dead" if rec.get("pid") is None else identity.service_state(rec, "index-watch", M.PROJECT, script, "run")


def _round_age(rec):
	"""Seconds since the last finished round (or the start) in the watcher record REC; time the machine slept does not count."""
	def num(key):
		"""The number under KEY, or None."""
		val = rec.get(key)
		return val if isinstance(val, (int, float)) and not isinstance(val, bool) else None
	last = num("last_round") or num("started")
	ages = [time.time() - last] if last else []
	if num("mono") is not None and time.monotonic() >= num("mono"):
		ages.append(time.monotonic() - num("mono"))
	return min(ages) if ages else 0.0


def _watch_command(script, *args):
	"""Run index-watch.py with ARGS; return its output in one line."""
	try:
		r = subprocess.run([sys.executable, "-I", script] + list(args), cwd=M.PROJECT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
		                   stderr=subprocess.STDOUT, timeout=60, env=dict(os.environ, SESSION_MASTER_PROJECT_DIR=M.PROJECT), **M.P.PC.text_kwargs())
		return " ".join(r.stdout.split())[-200:]
	except (OSError, subprocess.SubprocessError) as ex:
		return M.P.PC.subprocess_error(ex)


def check_watcher(dry):
	"""Start the index watcher again when the project uses it and it is dead or stuck; after `index-watch.py stop` it stays stopped."""
	script = os.path.join(M.KIT_DIR, "index-watch.py")
	try:
		with open(os.path.join(M.STATE, "rag-index-watch.json"), encoding="utf-8") as f:
			rec = json.load(f)
	except (OSError, ValueError):
		rec = {}
	rec = rec if isinstance(rec, dict) else {}
	conf = M._plugin_conf().get("rag_index")
	conf = conf if isinstance(conf, dict) else {}
	plugin = conf.get("enabled") is not False and any(r["name"] == "rag_index" for r in M._loaded_plugins())
	kit = rec.get("role") == "index-watch" or "mono" in rec	# neither: the watcher of another tool
	used = plugin or (rec.get("stopped") is False and kit) or (rec.get("pid") and "mono" in rec)
	if rec.get("stopped") or not used or not os.path.isfile(script):
		return [], []
	every = 10
	for val in (rec.get("every"), conf.get("every") if plugin else None):
		try:
			every = max(1, int(val))
		except (TypeError, ValueError):
			pass
	state, age = _watcher_state(rec, script), _round_age(rec)
	stuck = age > max(STUCK_S, 10 * every)
	if state != "dead" and not stuck:
		return [], []
	if state == "unknown":
		return [], ["index watcher: no finished round for %d min, and pid %s cannot be confirmed as the watcher; check it, then run "
		            "python3 -I %s stop and start" % (age / 60, rec.get("pid"), script)]
	what = "the index watcher (%s)" % ("it was not running" if state == "dead" else "no finished round for %d min" % (age / 60))
	if dry:
		return ["would start " + what], []
	replace = ["--replace-generation", rec["generation"]] if state == "alive" else []
	out = _watch_command(script, "start", "--automatic", "--every", str(every), *replace)
	if re.search(r"(started|running) pid \d+", out):
		return ["started " + what], []
	if "agent's run does not start" in out:
		return [], []	# the master's session starts it
	return [], ["index watcher does not start (%s); by hand: python3 -I %s start" % (out or "no output", script)]
