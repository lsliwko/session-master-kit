"""Lasting facts of the state folder, kept in the ledger, and `state-rebuild`, which writes the files back from them.

A fact is one revision `op: fact` with one fixed key per kind (KEYS): a snapshot holds only the last one of each kind, older
ones stay in the parts, and the task and question views ignore them. The master's task loop collects them from the files of
the state folder (hooks write nothing to the ledger). A fact is known by its source (_ident), never by its text: a source row
once recorded is not written again. What the ledger holds is read from the ledger itself; the file SEEN saves reading old parts
and old source rows again, so a run that is killed, a second run or a lost state folder records nothing twice.
Messages are not facts. Secrets are masked before writing (mask): the values of this process's variables with secret names,
and patterns, which can miss one."""
from collections import Counter
import glob
from hashlib import sha256
import json
import math
import os
import re
import sys
import time

from smk.base import local_rows
from smk.ledger import wire
from smk.base.binding import for_master
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.project.agent_env import secret_values

KINDS = ("session", "compaction", "restart", "setting", "refusals", "savings")
KEYS = {kind: "F:" + kind for kind in KINDS}
SEEN, TIMES = "facts-seen.json", "facts-time.json"
RESTARTS, CHANGES = "restarts.jsonl", "setting-changes.jsonl"
SAVINGS = "savings-daily.jsonl"
SETTINGS = ("general-settings.json", "dashboard-view-settings.json")
INTERVAL = 300	# seconds between two collect rounds of the task loop
CHUNK = 10	# facts written under one hold of the ledger lock; each is flushed to the disk by itself
YIELD = 0.1	# seconds without a lock between two chunks: the longest pause of a process that polls for the lock (platform_compat.lock_ex)
BUDGET = 60	# seconds of writing in one round; the rest follows in the next one
QUIET = 6 * 3600	# a session without a change for this long has ended
FRESH = 60	# a settings file changed this recently may still get its change row
_ADDITIVE = ("events", "tokens_saved", "usd_saved", "potential_tokens", "potential_usd", "over_cap")
SESSION_FIELDS = ("file", "provider", "kind", "model", "effort", "session", "project_id", "job", "job_kind", "start", "started", "duration_s",
                  "active_s", "active_basis", "requests", "input", "cache_read", "cache_creation", "output", "total_in", "peak_context",
                  "last_context", "base_context", "brief_chars", "fresh", "cold_cache_spikes", "cold_cache_tokens", "grown")


# ---- masking ----

_NAMES = r"(?:password|passwd|pwd|passphrase|secret[_-]?key|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret)"
_SECRET_KEY = re.compile(_NAMES + r"$", re.I)
# a value: a quoted text (also with escaped quotes, also not closed) with what clings to it, else the whole word
_VALUE = r"""(?:(?:\\+["'](?:(?!\\+["'])[^\n])*(?:\\+["'])?|"[^"\n]*"?|'[^'\n]*'?)\S*|\S+)"""
_MASKS = tuple((re.compile(pattern, flags), with_) for pattern, flags, with_ in (
	(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S, "***"),
	(r"(://)[^/\s:@'\"]*:[^/\s@'\"]+@", 0, r"\1***@"),
	(r"\b(?:sk-[A-Za-z0-9_-]{16,}|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|"
	 r"AIza[\w-]{30,}|ya29\.[\w-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|xox[abposr]-[\w-]{10,}|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{30,}|"
	 r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})", 0, "***"),
	(r"\b(bearer|basic)(\s+)(?=[A-Za-z._~+/=-]*[0-9+/=._~])[A-Za-z0-9._~+/=-]{16,}", re.I, r"\1\2***"),
	(r"(--(?:password|passwd|token|secret|api-key)[ \t]+)(?!-)" + _VALUE, re.I, r"\1***"),
	(r"(" + _NAMES + r"(?:(?:\\*[\"'])?[ \t]*[:=][ \t]*|[ \t]+is[ \t]+))" + _VALUE, re.I, r"\1***"),
	(r"[\w.+%-]+@(?:[\w-]+\.)+[A-Za-z]{2,}", 0, "***"),
))


def mask(value, secrets=None):
	"""VALUE (a JSON value) with keys, tokens, passwords and e-mail addresses in its texts replaced by ***, and made writable:
	no lone surrogate, no infinite number. mask(mask(x)) == mask(x)."""
	if secrets is None:
		secrets = secret_values()
	if isinstance(value, str):
		value = value.encode("utf-8", "replace").decode("utf-8")
		for secret in secrets:
			value = value.replace(secret, "***")
		for pattern, with_ in _MASKS:
			value = pattern.sub(with_, value)
		return value
	if isinstance(value, dict):
		return {mask(k, secrets): "***" if isinstance(v, str) and v and _SECRET_KEY.search(k) else mask(v, secrets)
		        for k, v in value.items()}
	if isinstance(value, list):
		return [mask(v, secrets) for v in value]
	if isinstance(value, float) and not math.isfinite(value):
		return None
	return value


# ---- the small sources ----

def note(state, name, row):
	"""Append ROW with the time to the source file NAME of the state folder; never fails the caller."""
	try:
		os.makedirs(state, exist_ok=True)
		PC.state_files().append_jsonl(os.path.join(state, name), [mask(dict(row, ts=time.time()))])
	except (OSError, TypeError, ValueError, KitError) as ex:
		print("facts: source not saved (%s)" % type(ex).__name__, file=sys.stderr)


def note_setting(state, name, who=None):
	"""Record that WHO changed the settings file NAME of the state folder, with its new content."""
	try:
		with open(os.path.join(state, name), encoding="utf-8") as f:
			value = local_rows.settings(name, json.load(f))
	except (OSError, ValueError, KitError) as ex:
		print("facts: setting not recorded (%s)" % type(ex).__name__, file=sys.stderr)
		return
	note(state, CHANGES, {"file": name, "who": who or "unknown", "value": value})


def _rows(path):
	"""The object rows of a statistics file, each with its SESSION_FIELDS only: the large lists of a line go before the next one is read."""
	from smk.providers.files import open_retry
	try:
		f = open_retry(path, "rb", seconds=None if PC.is_windows() else 0)
	except FileNotFoundError:
		return
	with f:
		for raw in f:
			try:
				row = json.loads(raw.decode("utf-8", "replace"))
			except (ValueError, RecursionError):
				continue
			if isinstance(row, dict):
				from smk.base import local_rows
				local_rows.check(row, path)
				yield {k: row[k] for k in SESSION_FIELDS if k in row}


def _new_rows(path, place):
	"""([(offset, row)], inode, end) of the whole lines of PATH after PLACE [inode, offset]; from the start when the file is
	another one or shorter. A line without its end is left for a later round."""
	try:
		with open(path, "rb") as f:
			st = os.fstat(f.fileno())
			at = place[1] if place and place[0] == st.st_ino and place[1] <= st.st_size else 0
			f.seek(at)
			data = f.read()
	except FileNotFoundError:
		return [], 0, 0
	rows = []
	for raw in data.split(b"\n")[:-1]:
		try:
			row = json.loads(raw.decode("utf-8", "replace"))
		except ValueError:
			row = None
		if isinstance(row, dict):
			from smk.base import local_rows
			row = local_rows.read(os.path.basename(path), row)
			row.pop("schema", None)
			rows.append((at, row))
		at += len(raw) + 1
	return rows, st.st_ino, at


def _stat(path):
	"""[inode, size, modification time] of PATH, None when it cannot be read."""
	try:
		st = os.stat(path)
	except OSError:
		return None
	return [st.st_ino, st.st_size, st.st_mtime_ns]


def _session_paths(state):
	"""The statistics files: the archives, then the live one."""
	paths = sorted(glob.glob(os.path.join(glob.escape(state), "archive", "session-stats-*.jsonl")))
	return paths + [os.path.join(state, "session-stats.jsonl")]


def _signature(state):
	"""{path: _stat} of every source file: equal signatures, no news."""
	from smk.base import state_files
	from smk.usage import run_history
	history = for_master(run_history, submod)
	names = ("compactions.jsonl", RESTARTS, CHANGES, "guard-savings.jsonl", history.REFUSALS, history.REFUSAL_COUNTS) + SETTINGS
	return {path: _stat(path) for path in _session_paths(state) + [os.path.join(state, name) for name in names]}


def _day(ts):
	"""The UTC day of the epoch time TS."""
	return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _appended(state, seen, places, name):
	"""The rows with a time that the append-only source NAME got since the last round."""
	rows, ino, end = _new_rows(os.path.join(state, name), seen["places"].get(name))
	places[name] = [ino, end]
	return [row for _, row in rows if isinstance(row.get("ts"), (int, float))]


def _project(row):
	"""The project of a statistics row: identical relative transcript names in different roots are distinct."""
	return row.get("project_id", "home")


def _sessions(state, now, seen, places):
	"""Token and time totals of a transcript, once per day: when the day is over or the session has ended. A file is read
	when it changed; the live one also on a new day and when a session may have ended."""
	from smk.usage.context_tuning import row_end
	today = _day(now)
	again = seen.get("day") != today or now >= seen.get("due", math.inf)
	latest = {}
	paths = _session_paths(state)
	for path in paths:
		name = os.path.relpath(path, state)
		sig = _stat(path)
		live = path == paths[-1]
		if sig == seen["places"].get(name) and not (live and again):
			continue
		for row in _rows(path):
			if row.get("kind") != "archive_rollup" and isinstance(row.get("file"), str):
				latest[_project(row), row["file"]] = name, row
		places[name] = sig
		if live:
			places["due"] = math.inf
	for name, row in latest.values():
		end = row_end(row)
		days = []
		if end is None:
			days.append("")
		else:
			if row["start"][:10] < today <= _day(end):	# runs over midnight: the day before is over
				days.append(_day(now - 86400))
			if _day(end) < today or end <= now - QUIET:
				days.append(_day(end))
			else:
				places["due"] = min(places.get("due", seen.get("due", math.inf)), end + QUIET)
				if name != os.path.relpath(paths[-1], state):
					places.pop(name, None)	# archived while it still ran: the archive is read again when the session is over
		for day in days:
			yield "session", {"day": day, "row": row}


def _plain(state, seen, places, kind, name):
	"""Every row of an append-only source (compactions, restarts)."""
	for row in _appended(state, seen, places, name):
		yield kind, {"row": row}


def _settings(state, now, seen, places):
	"""Every noted change, then the present content of a settings file that no note covers (a change by hand)."""
	noted = [row for row in _appended(state, seen, places, CHANGES) if row.get("file") in SETTINGS and "value" in row]
	for row in noted:
		yield "setting", {"row": row}
	for name in SETTINGS:
		path = os.path.join(state, name)
		try:
			changed = os.path.getmtime(path)
			with open(path, encoding="utf-8") as f:
				value = local_rows.settings(name, json.load(f))
		except (OSError, ValueError):
			continue
		if 0 <= now - changed < FRESH:
			places["fresh"] = min(places.get("fresh", math.inf), changed + FRESH)
			continue
		start = "setting|%r|" % name
		times = [float(key[len(start):]) for key in seen["ids"] if key.startswith(start)]
		times += [row["ts"] for row in noted if row["file"] == name]
		if not any(0 <= t - changed < FRESH for t in times):
			yield "setting", {"row": {"file": name, "who": "unknown", "value": value, "ts": changed}}


def _refusals(state, now):
	"""Refused commands of each ended UTC day: the larger of the daily counter and the rows still in the history."""
	from smk.base import state_files
	from smk.usage import run_history
	history = for_master(run_history, submod)
	counter, listed = Counter(), Counter()
	for day, rows in state_files.read_json(os.path.join(state, history.REFUSAL_COUNTS), default={}, kind=dict).items():
		for key, n in rows.items():
			project, _, what = key.partition("|")
			counter[day, project, what] = n
	for row in state_files.read_json(os.path.join(state, history.REFUSALS), default=[], kind=list):
		if isinstance(row, dict) and isinstance(row.get("time"), str):
			listed[row["time"][:10], str(row.get("project_id", "home")), "%s|%s" % (row.get("tool"), row.get("gate"))] += 1
	days = {}
	for (day, project, what), n in (counter | listed).items():
		if day < _day(now):
			days.setdefault(day, {}).setdefault(project, {})[what] = n
	for day, projects in sorted(days.items()):
		yield "refusals", {"day": day, "projects": projects}


def _savings(state, now, seen, places):
	"""Guard savings of each ended UTC day; a repeated event id counts once. The rows of today are read again."""
	name = "guard-savings.jsonl"
	rows, ino, keep = _new_rows(os.path.join(state, name), seen["places"].get(name))
	days, events = {}, set()
	for at, row in rows:
		if not isinstance(row.get("ts"), (int, float)):
			continue
		day = _day(row["ts"])
		if day >= _day(now):
			keep = min(keep, at)
			continue
		if row.get("event_id"):
			if row["event_id"] in events:
				continue
			events.add(row["event_id"])
		total = days.setdefault(day, {}).setdefault(str(row.get("guard")), dict.fromkeys(_ADDITIVE, 0))
		total["events"] += 1
		for k in _ADDITIVE[1:]:
			if isinstance(row.get(k), (int, float)):
				total[k] += row[k]
	places[name] = [ino, keep]
	for day, guards in sorted(days.items()):
		yield "savings", {"day": day, "guards": guards}


def _ident(kind, fact):
	"""The source of FACT: day, project and transcript file, day, or the row's own time with its file or session. Masked by pattern
	only, so it is the same in every environment."""
	row = fact.get("row", {})
	if kind == "session":
		what = (fact["day"], mask(_project(row), ()), mask(row["file"], ()))
	elif kind in ("refusals", "savings"):
		what = (fact["day"],)
	elif kind == "setting":
		what = (row["file"], row["ts"])
	else:
		what = (mask(row.get("session_id", row.get("name") if kind == "restart" else None), ()), row["ts"])
	return "|".join([kind, *map(repr, what)])


def _masked(fact):
	"""FACT masked; the fields that name the source as _ident reads them."""
	out = mask(fact)
	for key in ("file", "project_id", "session_id", "name"):
		if key in fact.get("row", {}):
			out["row"][key] = mask(fact["row"][key], ())
	return out


def gather(state, now, seen):
	"""([(kind, fact)] that the ledger does not hold, {source: place read to}); a source that cannot be read is reported and left."""
	out, places = [], {}
	for read in (lambda p: _sessions(state, now, seen, p),
	             lambda p: _plain(state, seen, p, "compaction", "compactions.jsonl"),
	             lambda p: _plain(state, seen, p, "restart", RESTARTS),
	             lambda p: _settings(state, now, seen, p), lambda p: _refusals(state, now),
	             lambda p: _savings(state, now, seen, p)):
		part = {}
		try:
			rejected = False
			for kind, fact in read(part):
				if _ident(kind, fact) in seen["ids"]:
					continue
				if kind == "restart" and "name" in fact["row"] and "restart|None|%r" % fact["row"]["ts"] in seen["ids"]:
					continue	# an older cache identified these by time alone
				value = _masked(fact)
				key = KEYS[kind]
				try:
					wire.validate(key, wire.encode_put({}, {key: value})[key], 1)
				except KitError as ex:
					if not rejected:
						print("facts: %s not saved (%s). The source remains available for retry." % (key, ex.args[0].split(": ", 1)[-1]), file=sys.stderr)
					rejected = True
					continue
				out.append((kind, value))
			if rejected:
				continue
		except (OSError, ValueError, TypeError, KeyError, AttributeError, KitError) as ex:
			print("facts: a source was left out (%s: %s)" % (type(ex).__name__, ex), file=sys.stderr)
			if isinstance(ex, OSError):	# a passing fault: read again in the next round, although no source changes
				places["fresh"] = min(places.get("fresh", math.inf), now)
		else:
			places.update(part)
	return out, places


# ---- what the ledger holds ----

def _empty(path):
	"""A record of nothing seen in the ledger PATH."""
	return {"ledger": os.path.abspath(path), "n": 0, "line": "", "ids": {}, "places": {}}


def scan(path, seen=None):
	"""Yield (number, line) of the ledger PATH from the one SEEN ends at; from the first one when that line is another one now
	(the ledger was restored or replaced), after emptying SEEN."""
	from smk.ledger import revisions as R
	archives, data = R._parts(path)
	seen = _empty(path) if seen is None else seen
	for again in (False, True):
		found = not seen["n"]
		for part in [*archives, None]:
			if part and int(part.name.split("-")[1]) < seen["n"]:
				continue
			lines = (R._verified(part) if part else data).splitlines()
			first = int(part.name.split("-")[0]) if part else (R._decode(lines[0])["n"] if lines else 0)
			for n, line in enumerate(lines, first):
				if n < seen["n"]:
					continue
				if n == seen["n"]:
					found = sha256(line).hexdigest() == seen["line"]
					if not found:
						break
					continue
				if found:
					yield n, line
			if not found and part is None:
				break
		if found or again:
			return
		seen.clear()
		seen.update(_empty(path))


def _catch_up(path, seen):
	"""Add to SEEN the facts written to the ledger PATH since it was saved."""
	from smk.ledger import revisions as R
	end = None
	for n, line in scan(path, seen):
		end = n, line
		if b'"op":"fact"' in line:
			for key, fact in R._decode(line)["put"].items():
				if key.startswith("F:"):
					seen["ids"][_ident(key[2:], wire.project(key, fact, {}))] = 1
	if end:
		seen["n"], seen["line"] = end[0], sha256(end[1]).hexdigest()


# ---- collect ----

def _seen(path, state):
	"""Under the ledger lock: SEEN brought up to date with the ledger PATH (not saved)."""
	from smk.ledger import busy, database, revisions as R
	sf = PC.state_files()
	db = R.database_for(path)
	if db:	# a last line cut off by a crash is completed from the database before it is looked for
		database.ensure(path, db)
		with busy.refusal(db, database.BUSY_MS / 1000):
			con = database._connect(db)
			try:
				database.sync(con, path, db)
			finally:
				con.close()
	seen = sf.read_json(os.path.join(state, SEEN), default=None, kind=dict)
	if not seen or seen.get("ledger") != os.path.abspath(path):
		seen = _empty(path)
	_catch_up(path, seen)
	return seen


def _basis(seen):
	"""What gather reads from SEEN about the places the sources were read to."""
	return json.dumps([seen.get(k) for k in ("places", "day", "due")], sort_keys=True)


def _locked(fn):
	"""Run FN under the master guard and the ledger lock."""
	from smk.ledger import host, store
	with open(host.up("GUARD"), "a+") as guard:
		host.up("lock_ex")(guard)
		return store._with_ledger_lock(fn)


def _sources(path, state, now):
	"""(basis, facts, places) for _round. The sources can be large, so they are read and parsed while no lock is held."""
	seen = _locked(lambda: _seen(path, state))
	return (_basis(seen), *gather(state, now, seen))


def _round(path, state, owner, now, found=None):
	"""Under the ledger lock: write up to CHUNK facts of FOUND (_sources; None = read here) that the ledger does not hold and take them from it.
	-> (written, True when some are left, the time at which to look again although no source changed), None when another
	run has read the sources on since FOUND."""
	from smk.ledger import host, revisions as R, store
	sf = PC.state_files()
	seen = _seen(path, state)
	if found is None:
		found = (_basis(seen), *gather(state, now, seen))
	basis, facts, places = found
	if basis != _basis(seen):
		return None
	places = dict(places)
	written, passed, left = 0, 0, False
	for kind, fact in facts:
		key = _ident(kind, fact)
		if key in seen["ids"]:
			passed += 1
			continue
		if written == CHUNK:
			left = True
			break
		host.up("verify_owner_fence")(owner)
		R.publish(path, by="task-loop", project="home", ts=store.ts_now(), op="fact", put={KEYS[kind]: fact},
		          kit=host.up("kit_version")(), fence=owner["fence_token"])
		seen["ids"][key] = 1
		written += 1
		passed += 1
	del facts[:passed]	# the next chunk goes on behind them
	_catch_up(path, seen)
	fresh = places.pop("fresh", math.inf)
	if not left:	# the sources are read on from here only when everything read is in the ledger
		due = places.pop("due", seen.get("due", math.inf))
		seen["places"].update(places)
		seen.update(day=_day(now), due=due)
	sf.write_json(os.path.join(state, SEEN), seen)
	return written, left, min(fresh, seen.get("due", math.inf))


def collect(state, owner, now=None):
	"""Write the new facts of the state folder into the ledger, for the master OWNER (its lock record).
	-> (number written, True when some are left for the next round)."""
	from smk.ledger import places, store
	path = places.ledger_path()
	if not (os.path.exists(path) or os.path.isdir(path + ".history")):
		return 0, False	# facts never start a ledger
	store.kit_checkout_guard(path)
	places.ledger_mode()
	now = time.time() if now is None else now
	signature = _signature(state)	# before the reading: what changes meanwhile is news next time
	total, left, due, found, end = 0, True, now, None, time.monotonic() + BUDGET
	while left:
		found = found or _sources(path, state, now)
		done = _locked(lambda: _round(path, state, owner, now, found))
		if done is None:
			found = None
		else:
			written, left, due = done
			total += written
		if time.monotonic() >= end:
			break
		if left:
			time.sleep(YIELD)	# a waiting process gets the locks between two chunks
	PC.state_files().write_json(os.path.join(state, TIMES),
	                            {"time": None if left else now, "day": _day(now), "due": due, "signature": signature})
	return total, left


def loop_step(state, owner, now=None):
	"""The task loop's round: when INTERVAL is over (at once while facts are left) collect, if there is news: a changed source,
	a new day, or the time of a session's end or of a settings note."""
	now = time.time() if now is None else now
	record = os.path.join(state, TIMES)
	sf = PC.state_files()
	last = sf.read_json(record, default={}, kind=dict)
	before = last.get("time")
	if isinstance(before, (int, float)):
		if 0 <= now - before < INTERVAL:
			return
		if last.get("day") == _day(now) and now < last.get("due", math.inf) and last.get("signature") == _signature(state):
			sf.write_json(record, dict(last, time=now))
			return
	collect(state, owner, now)


# ---- state-rebuild ----

def _read_facts(path):
	"""{kind: [fact]} of all ledger parts, in ledger order."""
	from smk.ledger import revisions as R
	out = {kind: [] for kind in KINDS}
	for _, line in scan(path):
		if b'"op":"fact"' in line:
			for key, fact in R._decode(line)["put"].items():
				if key[2:] in out:
					out[key[2:]].append(wire.project(key, fact, {}))
	return out


def rebuilt_files(path):
	"""{file name: text} of the state folder files that the facts of the ledger PATH give back."""
	facts = _read_facts(path)
	out = {}
	def lines(name, rows):
		"""A JSON-lines file, when there is a row."""
		if rows:
			from smk.base import local_rows
			out[name] = "".join(json.dumps(local_rows.new(name, row), ensure_ascii=False) + "\n" for row in rows)
	sessions = {(_project(f["row"]), f["row"]["file"]): f["row"] for f in facts["session"]}
	# the detail of a session is not recorded; its commands read these three fields
	lines("session-stats.jsonl", [dict(row, tools={}, biggest=[], reread={}) for row in sessions.values()])
	lines("compactions.jsonl", [f["row"] for f in facts["compaction"]])
	lines(RESTARTS, [f["row"] for f in facts["restart"]])
	lines(CHANGES, [f["row"] for f in facts["setting"]])
	for f in facts["setting"]:
		from smk.base import local_rows
		name = f["row"]["file"]
		out[name] = json.dumps(local_rows.document(name, f["row"]["value"], True), ensure_ascii=False, indent=2)
	counts = {f["day"]: {"%s|%s" % (project, what): n for project, rows in f["projects"].items() for what, n in rows.items()}
	          for f in facts["refusals"]}
	if counts:
		from smk.usage import run_history
		out[for_master(run_history, submod).REFUSAL_COUNTS] = json.dumps(counts, ensure_ascii=False)
	lines(SAVINGS, [dict(day=f["day"], guards=f["guards"]) for f in facts["savings"]])
	return out


def rebuild(state, to):
	"""`state-rebuild`: write the files into the folder TO, which is new or empty and not the state folder STATE -> their names."""
	from smk.ledger import places
	to = os.path.abspath(to)
	if os.path.realpath(to) == os.path.realpath(state) or os.path.exists(to) and os.path.exists(state) and os.path.samefile(to, state):
		raise KitError("state-rebuild: %s is the live state folder. Name a new or empty folder." % to)
	try:
		if os.path.lexists(to) and os.listdir(to):
			raise KitError("state-rebuild: %s is not empty. Nothing written; name a new or empty folder." % to)
		files = rebuilt_files(places.ledger_path())
		for name, text in files.items():
			PC.state_files().write_file(os.path.join(to, name), text.encode("utf-8"))
	except OSError as ex:
		raise KitError("state-rebuild: %s cannot be used as the folder (%s)" % (to, ex.strerror or ex))
	return list(files)
