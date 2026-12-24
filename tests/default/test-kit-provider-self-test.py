#!/usr/bin/env python3
"""Tests for the provider self-test (session-master-kit/provider_self_test.py): notes per gap, dedupe, resolve, in-use rule."""

import itertools
import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PST = tkit.load_path("pst_under_test", tkit.kit_path("provider_self_test", root=ROOT))
P = tkit.load_path("pst_providers", tkit.kit_path("providers", root=ROOT))

NOW = time.mktime(time.strptime("2026-12-14T12:00", "%Y-%m-%dT%H:%M"))
failures = []


def check(cond, label):
	"""Record and print one check."""
	print(("PASS " if cond else "FAIL ") + label)
	if not cond:
		failures.append(label)


def ledger_rows(path):
	"""Return the JSON rows of the ledger PATH."""
	try:
		with open(path, encoding="utf-8") as f:
			return [json.loads(x) for x in f if x.strip()]
	except OSError:
		return []


def open_notes(path):
	"""Return the open note rows (replayed) of the ledger PATH."""
	return [n for n in PST._replay(ledger_rows(path)).values() if n.get("status") in PST.OPEN_STATUSES]


def entry(pid, models=("m1",), remaining=50.0):
	"""Return a dashboard catalog entry (quota_hint = Provider.QUOTA_HINT, as the dashboard fills it)."""
	return {"id": pid, "label": pid.title(), "models": list(models), "model_discovery": "known" if models else "unsupported",
	        "quota_hint": P.get_provider(pid).QUOTA_HINT,
	        "quota": {"remaining_pct": remaining, "status": "ok", "source": "x" if remaining is not None else "local-stats", "detail": "d"}}


def row(pid, hours_ago=1, kind="session"):
	"""Return a session-ledger row of PID that started HOURS_AGO hours before NOW (UTC start, as the stats ledger writes it)."""
	t = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - hours_ago * 3600))
	return {"provider": pid, "kind": kind, "start": t, "duration_s": 60}


def check_refusal(write, label):
	"""Simulate a busy writer for the entire lock timeout without sleeping."""
	sf = PST.PC.state_files()
	with patch.object(sf.PC, "lock_try", return_value=False), patch.object(time, "monotonic", side_effect=itertools.count(0, 60)), \
	     patch.object(PST, "_read_rows", wraps=PST._read_rows) as read:
		try:
			write()
		except sf.LockTimeout:
			check(not read.called, label + " defers before reading notes")
		else:
			check(False, label + " must report the lock timeout")


with tempfile.TemporaryDirectory() as tmp:
	notes = os.path.join(tmp, "docs", "master-improvement-ledger.jsonl")
	state = os.path.join(tmp, "state")
	rows = [row("claude"), row("gpt"), row("gemini", hours_ago=24 * 9), row("cursor", kind="archive_rollup")]

	check(PST.providers_in_use(rows, NOW) == ["claude", "gpt"], "in use = ledger activity within 7 days (old and rollup rows ignored)")
	check(PST.providers_in_use([dict(row("gemini", hours_ago=24 * 8), duration_s=24 * 3600 * 2)], NOW) == ["gemini"], "activity end (start + duration) counts")

	if hasattr(time, "tzset"):	# the stats ledger writes UTC: the reader must not depend on the local zone
		old_tz = os.environ.get("TZ")
		try:
			os.environ["TZ"] = "XXX-10"	# UTC+10 without a tz database
			time.tzset()
			edge = row("gpt", hours_ago=24 * 7 - 5)	# 5 h inside the 7-day window; read as local time it would fall outside
			check(PST.providers_in_use([edge], NOW) == ["gpt"], "UTC start is read as UTC under a non-UTC TZ")
		finally:
			if old_tz is None:
				os.environ.pop("TZ", None)
			else:
				os.environ["TZ"] = old_tz
			time.tzset()

	# 1. in use with models + allowance: no note
	catalog = [entry("claude"), entry("gpt"), entry("gemini", models=(), remaining=None)]
	res = PST.evaluate(catalog, rows, notes, NOW)
	check([p["status"] for p in res["providers"]] == ["OK", "OK"] and not os.path.exists(notes), "models+allowance: OK, no note")
	check(PST.lines(res) == ["claude OK", "gpt OK"], "one printable line per provider in use")

	# 2. missing allowance: exactly one note
	catalog = [entry("claude", remaining=None), entry("gpt"), entry("gemini", models=(), remaining=None)]
	res = PST.evaluate(catalog, rows, notes, NOW)
	check(os.listdir(os.path.dirname(notes)) == [os.path.basename(notes)], "the lock of the notes lies outside the project")
	n = open_notes(notes)
	check(len(n) == 1 and n[0]["self_test_key"] == "claude:allowance", "missing allowance: one note for claude:allowance")
	check(res["providers"][0]["status"] == "GAP" and res["providers"][0]["gaps"] == ["allowance"] and res["changed"], "result reports the gap and the change")
	text = n[0]["details"] + n[0]["recommendation"] + n[0]["title"]
	check("Claude" in text and "allowance" in text and "dashboard.py --self-test" in text and "statusLine" in text, "note names provider, gap, sources and verification")
	check(n[0]["status"] == "open" and n[0]["event"] == "add" and n[0]["note_id"].startswith("MI-"), "note has the ledger add format")
	check(PST.lines(res)[0].startswith("claude GAP allowance (MI-"), "gap line names the note id")

	# 3. second run: still one note
	res = PST.evaluate(catalog, rows, notes, NOW + 60)
	check(len(open_notes(notes)) == 1 and len(ledger_rows(notes)) == 1 and not res["changed"], "second run adds no note")

	# a models gap on another provider adds its own note
	catalog[1] = entry("gpt", models=())
	PST.evaluate(catalog, rows, notes, NOW + 120)
	keys = sorted(x["self_test_key"] for x in open_notes(notes))
	check(keys == ["claude:allowance", "gpt:models"], "a different gap opens its own note: %s" % keys)

	# 4. gap fixed: the note closes after two healthy readings, not after one
	catalog = [entry("claude"), entry("gpt"), entry("gemini", models=(), remaining=None)]
	res = PST.evaluate(catalog, rows, notes, NOW + 180)
	check(len(open_notes(notes)) == 2 and res["changed"], "first healthy reading: notes stay open")
	res = PST.evaluate(catalog, rows, notes, NOW + 200)
	check(len(open_notes(notes)) == 2, "a second reading within the healthy step counts as the same reading")
	res = PST.evaluate(catalog, rows, notes, NOW + 180 + PST.HEALTHY_STEP + 1)
	check(open_notes(notes) == [] and res["changed"], "second healthy reading: notes resolved")
	done = [r for r in ledger_rows(notes) if r.get("event") == "done"]
	check(len(done) == 2 and all(d["status"] == "done" and d.get("result") for d in done), "done events carry a result")
	size = len(ledger_rows(notes))
	PST.evaluate(catalog, rows, notes, NOW + 900)
	check(len(ledger_rows(notes)) == size, "a passing run writes nothing")

	# gap returns after resolution: the same note reopens (one note per provider and gap)
	catalog[0] = entry("claude", remaining=None)
	PST.evaluate(catalog, rows, notes, NOW + 1000)
	check(len(open_notes(notes)) == 1 and open_notes(notes)[0]["note_id"] == "MI-0001", "gap returns: the closed note reopens")
	check(len({r["note_id"] for r in ledger_rows(notes) if r.get("event") == "add"}) == 2, "no third note was added")

	# a gap that stays: one note with a last-seen time, refreshed at most hourly; a healthy reading is reset by a gap
	n1 = len(ledger_rows(notes))
	PST.evaluate(catalog, rows, notes, NOW + 1100)
	check(len(ledger_rows(notes)) == n1, "gap seen again within the hour writes nothing")
	PST.evaluate(catalog, rows, notes, NOW + 1000 + PST.LAST_SEEN_STEP + 1)
	note = open_notes(notes)[0]
	check(len(ledger_rows(notes)) == n1 + 1 and note["last_seen_epoch"] == NOW + 1000 + PST.LAST_SEEN_STEP + 1, "last-seen time is refreshed on the same note")
	good = [entry("claude"), entry("gpt")]
	PST.evaluate(good, rows, notes, NOW + 6000)
	check(open_notes(notes)[0]["healthy_readings"] == 1, "one healthy reading is recorded")
	PST.evaluate(catalog, rows, notes, NOW + 7000)
	check(open_notes(notes)[0]["healthy_readings"] == 0, "a gap resets the healthy readings")
	PST.evaluate(good, rows, notes, NOW + 9000)
	PST.evaluate(good, rows, notes, NOW + 9400)
	check(open_notes(notes) == [], "alternating gap and healthy snapshots: two healthy readings in a row close it")

	# a used provider missing from the catalogue is unknown: nothing opens, nothing closes
	PST.evaluate(catalog, rows, notes, NOW + 10000)
	check(len(open_notes(notes)) == 1, "gap reopens again")
	res = PST.evaluate([entry("gpt")], rows, notes, NOW + 11000)
	check(len(open_notes(notes)) == 1 and [p["status"] for p in res["providers"] if p["id"] == "claude"] == ["UNKNOWN"], "missing catalogue entry = unknown, note stays open")
	check("claude UNKNOWN (no catalogue entry)" in PST.lines(res), "unknown provider has its own line")
	res = PST.evaluate([entry("gpt")], [row("gpt")], notes, NOW + 12000)
	check(open_notes(notes) == [], "unused provider: open note closed quietly")
	before = len(ledger_rows(notes))
	PST.evaluate([entry("gpt")], [row("gpt"), row("gemini", hours_ago=24 * 9)], notes, NOW + 13000)
	check(len(ledger_rows(notes)) == before, "unused providers write nothing")
	PST.evaluate(catalog, rows, notes, NOW + 14000)

	# 5. unused provider: never checked; its open note is closed
	res = PST.evaluate(catalog, [row("gpt")], notes, NOW + 360)
	check([p["id"] for p in res["providers"]] == ["gpt"], "unused provider (claude) is not checked")
	check(open_notes(notes) == [], "its open note is closed when the provider is no longer in use")

	# existing ids of other notes are respected
	other = os.path.join(tmp, "docs", "other.jsonl")
	os.makedirs(os.path.dirname(other), exist_ok=True)
	with open(other, "w") as f:
		f.write(json.dumps({"note_id": "MI-0007", "event": "add", "status": "open", "title": "t"}) + "\n")
	PST.evaluate([entry("claude", remaining=None)], [row("claude")], other, NOW)
	check([x["note_id"] for x in open_notes(other) if x.get("self_test_key")] == ["MI-0008"], "ids continue after existing notes")

	# first bad readings: kept until the second one, dropped when healthy, stale or damaged
	gap = [entry("claude", remaining=None)]
	two = os.path.join(tmp, "docs", "two.jsonl")
	def read(at, bad, table=gap):
		"""One evaluation of claude AT seconds after NOW with the first readings BAD; the open notes after it."""
		PST.evaluate(table, [row("claude")], two, NOW + at, bad=bad)
		return open_notes(two)
	bad = {}
	read(0, bad)
	read(100, bad, [entry("claude")])
	check(read(400, bad) == [], "a healthy reading between two bad ones forgets the first")
	check(read(400 + PST.BAD_AGE + 100, bad) == [], "a stale first reading does not count as one of the two")
	bad = {"claude:allowance": NOW - 2 * 86400}
	check(read(0, bad) == [], "a second reading two days after the first opens no note")
	for value in ("x", None, 1e12):
		bad = {"claude:allowance": value}
		check(read(0, bad) == [] and bad == {"claude:allowance": NOW}, "a damaged first reading %r is replaced by now" % (value,))
	check(read(PST.HEALTHY_STEP - 1, bad) == [], "just under the step: no note")
	check(len(read(PST.HEALTHY_STEP, bad)) == 1 and bad == {}, "at the step: the note opens and the first reading is used up")
	at = PST.HEALTHY_STEP + PST.LAST_SEEN_STEP + 1
	check(read(at, bad)[0]["last_seen_epoch"] == NOW + at and bad == {}, "an open note is refreshed at once")

	# throttle
	thr = os.path.join(tmp, "docs", "thr.jsonl")
	# two bad readings open a note: a single one, or a second within the step, does not
	first = PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW - 3 * PST.THROTTLE_SECONDS)
	PST.run_throttled([entry("claude")], [row("claude")], thr, state, NOW - PST.THROTTLE_SECONDS - 1)
	check(not first["changed"] and first["providers"][0]["status"] == "GAP" and open_notes(thr) == [], "bad then good: no note")
	PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW - 100, force=True)
	PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW - 90, force=True)
	check(open_notes(thr) == [], "two bad readings within the step: no note")
	os.remove(os.path.join(state, PST.STATE_FILE))
	PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW - PST.THROTTLE_SECONDS - 1)
	r1 = PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW)
	r2 = PST.run_throttled([entry("claude")], [row("claude")], thr, state, NOW + 60)
	check(r1["changed"] and not r2["changed"] and r2["providers"][0]["status"] == "GAP" and len(open_notes(thr)) == 1, "throttled run reuses the stored result")
	r3 = PST.run_throttled([entry("claude")], [row("claude")], thr, state, NOW + PST.THROTTLE_SECONDS + 1)
	check(r3["providers"][0]["status"] == "OK" and len(open_notes(thr)) == 1, "after the interval the check runs again (first healthy reading)")
	r3 = PST.run_throttled([entry("claude")], [row("claude")], thr, state, NOW + 2 * PST.THROTTLE_SECONDS + 2)
	check(open_notes(thr) == [], "the second healthy reading closes the note")
	r4 = PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW + 3 * PST.THROTTLE_SECONDS, force=True)
	check(r4["providers"][0]["status"] == "GAP" and open_notes(thr) == [], "force bypasses the throttle; one bad reading reopens nothing")
	PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW + 4 * PST.THROTTLE_SECONDS)
	check(len(open_notes(thr)) == 1, "the second bad reading reopens the note")

	# Both writers must retry from the current ledger after a missed lock.
	project = os.path.join(tmp, "retry")
	notes = os.path.join(project, "docs", "master-improvement-ledger.jsonl")
	due = NOW + 6 * PST.THROTTLE_SECONDS
	clock = os.path.join(state, PST.STATE_FILE)
	with open(clock, "rb") as f:
		before = f.read()
	gap = [entry("gpt", models=())]
	PST.run_throttled(gap, [row("gpt")], notes, state, due - PST.THROTTLE_SECONDS)
	with open(clock, "rb") as f:
		before = f.read()
	check_refusal(lambda: PST.run_throttled(gap, [row("gpt")], notes, state, due), "self-test")
	with open(clock, "rb") as f:
		check(f.read() == before and not os.path.exists(notes), "lock refusal preserves the success clock and ledger")
	retry = PST.run_throttled(gap, [row("gpt")], notes, state, due + 1)
	check(retry["changed"] and len(ledger_rows(notes)) == 1, "the next self-test retries immediately")

	host = SimpleNamespace(CONFIG={}, PROJECT=project, PROJECT_RECORD=SimpleNamespace(path=project, config={}, registry=None), STATE=state, LEDGER=thr, _submod=lambda name: PST)
	feedback = tkit.load("model_feedback", root=ROOT, attrs={"M": host})
	with patch.object(feedback, "table", return_value=[]), patch.object(feedback, "patterns", return_value=[
	        ("key", {"provider": "gpt", "model": "m1", "kind": "code"}, "details", "proposal")]):
		preview = feedback.maintain(True, due)
		check_refusal(lambda: feedback.maintain(False, due), "model feedback")
		check(len(ledger_rows(notes)) == 1, "neither preview nor a refused feedback write appends a note")
		check(feedback.maintain(False, due) == preview and len(preview) == 1 and not feedback.maintain(False, due),
		      "feedback retry applies the preview exactly once")

print("%d failure(s)" % len(failures))
sys.exit(1 if failures else 0)
