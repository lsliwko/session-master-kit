"""Provider self-test: every provider in use must report a model list and a remaining allowance.

A provider is "in use" when a session-ledger row shows activity within the last seven days. For each such
provider the dashboard catalog entry must hold (a) a non-empty model list and (b) a remaining allowance
(`quota.remaining_pct` is not None, which also covers a tokens/requests budget converted from a plan limit).
A gap seen by two readings at least
five minutes apart opens exactly one improvement note in the append-only master improvement ledger. A gap seen again only
refreshes the note's last-seen time (or reopens the note it closed earlier); the note is closed with a `done` event after two
healthy readings in a row. A provider without a catalogue entry is reported as unknown and its notes stay untouched; providers
not in use stay quiet. Notes carry `self_test_key` ("<provider>:<gap>") for
deduplication.
"""
import json
import os
import sys
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

from smk.base import side_files  # noqa: E402
from smk.base import timefmt  # noqa: E402

IN_USE_DAYS = 7
THROTTLE_SECONDS = 600
GAPS = ("models", "allowance")
STATE_FILE = "provider-self-test.json"
LAST_SEEN_STEP = 3600	# a gap that is seen again refreshes last_seen of its note at most this often
HEALTHY_TO_CLOSE = 2	# healthy readings in a row before a note is closed
HEALTHY_STEP = 300	# readings closer together than this count as one
BAD_AGE = 86400	# a first bad reading older than this is forgotten
OPEN_STATUSES = ("open", "doing", "blocked", "tasked")

_DEFAULT_HINT = (	# a catalog entry's "quota_hint" (Provider.QUOTA_HINT) replaces this generic advice
	"Look for a local usage or limit source of the provider CLI (status command, local telemetry or log files, "
	"rate-limit errors in its transcripts) in provider_quota.py `probe_all_providers`, or set a plan budget "
	"in session-master.json (`provider_quotas.budgets.<provider>.weekly_token_budget`, source `local-budget`)."
)
_MODEL_HINT = (
	"Add a live model listing for the provider (provider CLI model command, or a local catalog) in "
	"dashboard.py `_read_general_settings`, or list the known models under `provider_models.<provider>` in "
	"session-master.json."
)


_parse_ts = timefmt.parse_utc


def providers_in_use(stats_rows, now=None, days=IN_USE_DAYS):
	"""Return the sorted provider ids with ledger activity (start + duration) inside the last DAYS days."""
	now = time.time() if now is None else now
	cutoff = now - days * 86400
	used = set()
	for r in stats_rows:
		if r.get("kind") == "archive_rollup" or not r.get("provider"):
			continue
		start = _parse_ts(r.get("start"))
		if start is None:
			continue
		try:
			end = start + float(r.get("duration_s") or 0)
		except (TypeError, ValueError):
			end = start
		if end >= cutoff:
			used.add(str(r["provider"]))
	return sorted(used)


def check_provider(entry):
	"""Return the list of gaps ("models", "allowance") of one dashboard catalog ENTRY."""
	gaps = []
	if not entry.get("models"):
		gaps.append("models")
	if (entry.get("quota") or {}).get("remaining_pct") is None:
		gaps.append("allowance")
	return gaps


def _read_rows(path):
	"""Return the JSON rows of the ledger PATH (missing file = no rows; bad lines are skipped)."""
	return PC.state_files().read_rows(path)


def _replay(rows):
	"""Replay ledger events into {note_id: current note}."""
	items = {}
	for row in rows:
		ident = row.get("note_id")
		if not ident:
			continue
		if row.get("event") == "add":
			items[ident] = dict(row)
		elif ident in items and row.get("event") != "comment":
			items[ident].update(row)
	return items


def _next_id(rows):
	"""Return the next free MI-nnnn note id."""
	nums = []
	for r in rows:
		ident = str(r.get("note_id") or "")
		if ident.startswith("MI-") and ident[3:].isdigit():
			nums.append(int(ident[3:]))
	return "MI-%04d" % (max(nums or [0]) + 1)


def _note_text(entry, provider, gap):
	"""Return (title, details, expected, recommendation) of the note for PROVIDER and GAP."""
	label = entry.get("label") or provider
	if gap == "models":
		details = "%s is in use (session ledger, last %d days) but the dashboard catalog holds no model list (model_discovery=%s)." % (
			label, IN_USE_DAYS, entry.get("model_discovery") or "?")
		hint = _MODEL_HINT
	else:
		q = entry.get("quota") or {}
		details = "%s is in use (session ledger, last %d days) but no remaining allowance is known (quota source=%s, status=%s, detail: %s)." % (
			label, IN_USE_DAYS, q.get("source") or "none", q.get("status") or "unknown", q.get("detail") or "-")
		hint = entry.get("quota_hint") or _DEFAULT_HINT
	expected = "The Providers panel shows the %s for %s." % ("model list" if gap == "models" else "remaining allowance", label)
	recommendation = hint + " Verify: `python3 -I session-master-kit/dashboard.py --self-test` prints `%s OK`." % provider
	return "Provider self-test: %s lacks %s" % (label, gap), details, expected, recommendation


def _append(path, row):
	"""Append one compact JSON event to the ledger PATH and fsync it."""
	PC.state_files().append_jsonl(path, [row], fsync=True, ensure_ascii=False, separators=(",", ":"))


def _locked(path, lock_path=None):
	"""Require the notes writer lock before reading the ledger or allocating an ID."""
	return PC.state_files().locked(lock_path, suffix="") if lock_path else side_files.lock(path, suffix=".self-test.lock")


def evaluate(catalog, stats_rows, notes_path, now=None, lock_path=None, bad=None):
	"""Run the self-test: keep one note per provider and gap, close it after two healthy readings.

	BAD = {"provider:gap": epoch of the first bad reading}, kept by the caller and changed here: a note is added or reopened only at
	a bad reading at least HEALTHY_STEP after the first one. Without BAD a gap counts at once.
	A gap that is seen again only refreshes `last_seen` of its note (at most once per LAST_SEEN_STEP seconds) or reopens the
	note it closed earlier. A used provider without a catalogue entry is UNKNOWN: its notes stay as they are. A provider that is
	not in use stays quiet: no note is opened and its open notes are closed.
	Returns {"checked_at", "providers": [{"id", "status": "OK"|"GAP"|"UNKNOWN", "gaps", "notes": {gap: id}}], "changed"}.
	"""
	now = time.time() if now is None else now
	stamp = timefmt.format_utc(now)
	in_use = providers_in_use(stats_rows, now)
	by_id = {c["id"]: c for c in catalog}
	with _locked(notes_path, lock_path):
		rows = _read_rows(notes_path)
		open_notes, closed_notes = {}, {}
		for note in _replay(rows).values():
			key = note.get("self_test_key")
			if not key:
				continue
			if note.get("status", "open") in OPEN_STATUSES:
				open_notes[key] = note
			elif note.get("status") == "done":
				closed_notes[key] = note
		changed = False
		out = []

		def write(row):
			"""Append ROW to the ledger and to the rows in memory."""
			_append(notes_path, row)
			rows.append(row)

		for pid in sorted(set(in_use) | {k.split(":")[0] for k in open_notes}):
			entry = by_id.get(pid)
			used = pid in in_use
			if used and not entry:
				out.append({"id": pid, "status": "UNKNOWN", "gaps": [], "notes": {g: open_notes["%s:%s" % (pid, g)]["note_id"]
				            for g in GAPS if "%s:%s" % (pid, g) in open_notes}})
				continue
			gaps = check_provider(entry) if used else []
			notes = {}
			for gap in GAPS:
				key = "%s:%s" % (pid, gap)
				note = open_notes.get(key)
				waiting = False
				if bad is not None:
					if gap not in gaps or note is not None:
						bad.pop(key, None)
					else:
						first = _num(bad.get(key))
						if not 0 < first <= now or now - first > BAD_AGE:	# none, damaged or stale: this is the first one
							first = bad[key] = now
						waiting = now - first < HEALTHY_STEP
						if not waiting:
							del bad[key]
				if waiting:
					continue
				if gap in gaps:
					if note is None and key in closed_notes:
						ident = closed_notes[key]["note_id"]
						write({"ts": stamp, "note_id": ident, "event": "reopen", "status": "open", "master": "provider-self-test",
						       "last_seen": stamp, "last_seen_epoch": now, "healthy_readings": 0})
						changed = True
					elif note is None:
						ident = _next_id(rows)
						title, details, expected, rec = _note_text(entry, pid, gap)
						write({"ts": stamp, "note_id": ident, "event": "add", "status": "open", "created_at": stamp,
						       "provider": pid, "provider_label": entry.get("label") or pid, "master": "provider-self-test",
						       "kind": "improvement", "priority": "medium", "title": title, "details": details,
						       "expected": expected, "recommendation": rec, "self_test_key": key,
						       "last_seen": stamp, "last_seen_epoch": now, "healthy_readings": 0})
						changed = True
					else:
						ident = note["note_id"]
						fields = {}
						if note.get("healthy_readings"):
							fields["healthy_readings"] = 0
						if now - _num(note.get("last_seen_epoch")) >= LAST_SEEN_STEP:
							fields.update(last_seen=stamp, last_seen_epoch=now)
						if fields:
							write(dict(fields, ts=stamp, note_id=ident, event="update", master="provider-self-test"))
							changed = True
					notes[gap] = ident
				elif note is not None:
					ident = note["note_id"]
					count = int(_num(note.get("healthy_readings")))
					if not used:
						write({"ts": stamp, "note_id": ident, "event": "done", "status": "done", "master": "provider-self-test",
						       "result": "self-test passes again (provider no longer in use)"})
						changed = True
					elif now - _num(note.get("healthy_epoch")) >= HEALTHY_STEP:
						if count + 1 >= HEALTHY_TO_CLOSE:
							write({"ts": stamp, "note_id": ident, "event": "done", "status": "done", "master": "provider-self-test",
							       "result": "self-test passes again (gap fixed, %d healthy readings)" % HEALTHY_TO_CLOSE})
						else:
							write({"ts": stamp, "note_id": ident, "event": "update", "master": "provider-self-test",
							       "healthy_readings": count + 1, "healthy_epoch": now})
						changed = True
					if used:
						notes[gap] = ident
			if used:
				out.append({"id": pid, "status": "GAP" if gaps else "OK", "gaps": gaps, "notes": notes})
	return {"checked_at": stamp, "providers": out, "changed": changed}


def _num(value):
	"""Return VALUE as a float, 0.0 when it is missing or not a number."""
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def lines(result):
	"""Return one printable line per provider of a RESULT of `evaluate`."""
	out = []
	for p in result.get("providers", []):
		if p["status"] == "OK":
			out.append("%s OK" % p["id"])
		elif p["status"] == "UNKNOWN":
			out.append("%s UNKNOWN (no catalogue entry)" % p["id"])
		else:
			out.append("%s %s" % (p["id"], " ".join("GAP %s (%s)" % (g, p["notes"].get(g, "?")) for g in p["gaps"])))
	return out


def run_throttled(catalog, stats_rows, notes_path, state_dir, now=None, interval=THROTTLE_SECONDS, force=False):
	"""Run `evaluate` at most once per INTERVAL seconds; in between return the stored result (changed=False)."""
	now = time.time() if now is None else now
	path = os.path.join(state_dir, STATE_FILE)
	bad = {}
	try:
		with open(path, encoding="utf-8") as f:
			last = json.load(f)
		bad = dict(last.get("bad") or {})
	except (OSError, ValueError, TypeError, AttributeError):
		last = None
	if not force:
		try:
			if now - float(last.get("ts", 0)) < interval and isinstance(last.get("result"), dict):
				return dict(last["result"], changed=False)
		except (ValueError, TypeError, KeyError, AttributeError):
			pass
	# the improvement-notes plugin appends under this lock file: one lock for both writers of the ledger
	result = evaluate(catalog, stats_rows, notes_path, now, os.path.join(state_dir, "plugins", "master_notes", "master-notes-ledgers.lock"), bad=bad)
	try:
		PC.state_files().write_json(path, {"ts": now, "result": result, "bad": bad})
	except OSError:
		pass
	return result
