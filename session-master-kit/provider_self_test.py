"""Provider self-test: every provider in use must report a model list and a remaining allowance.

A provider is "in use" when a session-ledger row shows activity within the last seven days. For each such
provider the dashboard catalog entry must hold (a) a non-empty model list and (b) a remaining allowance
(`quota.remaining_pct` is not None, which also covers a tokens/requests budget converted from a plan limit).
Each gap opens exactly one improvement note in the append-only master improvement ledger; the note is closed
with a `done` event as soon as the check passes again. Notes carry `self_test_key` ("<provider>:<gap>") for
deduplication.
"""
import json
import os
import sys
import time


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()

IN_USE_DAYS = 7
THROTTLE_SECONDS = 600
GAPS = ("models", "allowance")
STATE_FILE = "provider-self-test.json"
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


def _parse_ts(text):
	"""Return the epoch seconds of a ledger timestamp such as 2026-12-14T15:07, or None."""
	text = str(text or "")[:19]
	for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
		try:
			return time.mktime(time.strptime(text, fmt))
		except ValueError:
			continue
	return None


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
	rows = []
	try:
		with open(path, encoding="utf-8") as f:
			for line in f:
				try:
					row = json.loads(line)
				except ValueError:
					continue
				if isinstance(row, dict):
					rows.append(row)
	except OSError:
		pass
	return rows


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
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "a", encoding="utf-8", newline="\n") as f:
		f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
		f.flush()
		os.fsync(f.fileno())


def _locked(path):
	"""Return an open exclusive lock file for the ledger PATH (best effort; released on close)."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	f = open(path + ".self-test.lock", "a+")
	PC.lock_best_effort(f)
	return f


def evaluate(catalog, stats_rows, notes_path, now=None):
	"""Run the self-test: open one note per new gap, close notes whose gap is fixed.

	Returns {"checked_at", "providers": [{"id", "status": "OK"|"GAP"|"UNUSED", "gaps", "notes": {gap: id}}], "changed"}.
	"""
	now = time.time() if now is None else now
	stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
	in_use = providers_in_use(stats_rows, now)
	by_id = {c["id"]: c for c in catalog}
	lock = _locked(notes_path)
	try:
		rows = _read_rows(notes_path)
		open_notes = {}
		for note in _replay(rows).values():
			key = note.get("self_test_key")
			if key and note.get("status", "open") in OPEN_STATUSES:
				open_notes[key] = note["note_id"]
		changed = False
		out = []
		for pid in sorted(set(in_use) | {k.split(":")[0] for k in open_notes}):
			entry = by_id.get(pid)
			used = pid in in_use
			gaps = check_provider(entry) if (entry and used) else []
			notes = {}
			for gap in GAPS:
				key = "%s:%s" % (pid, gap)
				if gap in gaps:
					if key not in open_notes:
						ident = _next_id(rows)
						title, details, expected, rec = _note_text(entry, pid, gap)
						row = {"ts": stamp, "note_id": ident, "event": "add", "status": "open", "created_at": stamp,
						       "provider": pid, "provider_label": entry.get("label") or pid, "master": "provider-self-test",
						       "kind": "improvement", "priority": "medium", "title": title, "details": details,
						       "expected": expected, "recommendation": rec, "self_test_key": key}
						_append(notes_path, row)
						rows.append(row)
						open_notes[key] = ident
						changed = True
					notes[gap] = open_notes[key]
				elif key in open_notes:
					ident = open_notes.pop(key)
					row = {"ts": stamp, "note_id": ident, "event": "done", "status": "done", "master": "provider-self-test",
					       "result": "self-test passes again (%s)" % ("provider no longer in use" if not used else "gap fixed")}
					_append(notes_path, row)
					rows.append(row)
					changed = True
			if used:
				out.append({"id": pid, "status": "GAP" if gaps else "OK", "gaps": gaps, "notes": notes})
	finally:
		lock.close()
	return {"checked_at": stamp, "providers": out, "changed": changed}


def lines(result):
	"""Return one printable line per provider of a RESULT of `evaluate`."""
	out = []
	for p in result.get("providers", []):
		if p["status"] == "OK":
			out.append("%s OK" % p["id"])
		else:
			out.append("%s %s" % (p["id"], " ".join("GAP %s (%s)" % (g, p["notes"].get(g, "?")) for g in p["gaps"])))
	return out


def run_throttled(catalog, stats_rows, notes_path, state_dir, now=None, interval=THROTTLE_SECONDS, force=False):
	"""Run `evaluate` at most once per INTERVAL seconds; in between return the stored result (changed=False)."""
	now = time.time() if now is None else now
	path = os.path.join(state_dir, STATE_FILE)
	if not force:
		try:
			with open(path, encoding="utf-8") as f:
				last = json.load(f)
			if now - float(last.get("ts", 0)) < interval and isinstance(last.get("result"), dict):
				return dict(last["result"], changed=False)
		except (OSError, ValueError, TypeError):
			pass
	result = evaluate(catalog, stats_rows, notes_path, now)
	try:
		os.makedirs(state_dir, exist_ok=True)
		with open(path, "w", encoding="utf-8") as f:
			json.dump({"ts": now, "result": result}, f)
	except OSError:
		pass
	return result
