#!/usr/bin/env python3
"""Tests for the provider self-test (session-master-kit/provider_self_test.py): notes per gap, dedupe, resolve, in-use rule."""

import importlib.util
import json
import os
import sys
import tempfile
import time

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("pst_under_test", os.path.join(ROOT, "session-master-kit", "provider_self_test.py"))
PST = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PST)
_pspec = importlib.util.spec_from_file_location("pst_providers", os.path.join(ROOT, "session-master-kit", "providers", "__init__.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)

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
	"""Return a session-ledger row of PID that started HOURS_AGO hours before NOW."""
	t = time.strftime("%Y-%m-%dT%H:%M", time.localtime(NOW - hours_ago * 3600))
	return {"provider": pid, "kind": kind, "start": t, "duration_s": 60}


with tempfile.TemporaryDirectory() as tmp:
	notes = os.path.join(tmp, "docs", "master-improvement-ledger.jsonl")
	state = os.path.join(tmp, "state")
	rows = [row("claude"), row("gpt"), row("gemini", hours_ago=24 * 9), row("cursor", kind="archive_rollup")]

	check(PST.providers_in_use(rows, NOW) == ["claude", "gpt"], "in use = ledger activity within 7 days (old and rollup rows ignored)")
	check(PST.providers_in_use([dict(row("gemini", hours_ago=24 * 8), duration_s=24 * 3600 * 2)], NOW) == ["gemini"], "activity end (start + duration) counts")

	# 1. in use with models + allowance: no note
	catalog = [entry("claude"), entry("gpt"), entry("gemini", models=(), remaining=None)]
	res = PST.evaluate(catalog, rows, notes, NOW)
	check([p["status"] for p in res["providers"]] == ["OK", "OK"] and not os.path.exists(notes), "models+allowance: OK, no note")
	check(PST.lines(res) == ["claude OK", "gpt OK"], "one printable line per provider in use")

	# 2. missing allowance: exactly one note
	catalog = [entry("claude", remaining=None), entry("gpt"), entry("gemini", models=(), remaining=None)]
	res = PST.evaluate(catalog, rows, notes, NOW)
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

	# 4. gap fixed: note resolved
	catalog = [entry("claude"), entry("gpt"), entry("gemini", models=(), remaining=None)]
	res = PST.evaluate(catalog, rows, notes, NOW + 180)
	check(open_notes(notes) == [] and res["changed"], "gap fixed: notes resolved")
	done = [r for r in ledger_rows(notes) if r.get("event") == "done"]
	check(len(done) == 2 and all(d["status"] == "done" and d.get("result") for d in done), "done events carry a result")
	PST.evaluate(catalog, rows, notes, NOW + 240)
	check(len(ledger_rows(notes)) == 4, "a passing run writes nothing")

	# gap returns after resolution: a new note opens
	catalog[0] = entry("claude", remaining=None)
	PST.evaluate(catalog, rows, notes, NOW + 300)
	check(len(open_notes(notes)) == 1 and open_notes(notes)[0]["note_id"] == "MI-0003", "gap returns: new note with the next id")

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

	# throttle
	thr = os.path.join(tmp, "docs", "thr.jsonl")
	r1 = PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW)
	r2 = PST.run_throttled([entry("claude")], [row("claude")], thr, state, NOW + 60)
	check(r1["changed"] and not r2["changed"] and r2["providers"][0]["status"] == "GAP" and len(open_notes(thr)) == 1, "throttled run reuses the stored result")
	r3 = PST.run_throttled([entry("claude")], [row("claude")], thr, state, NOW + PST.THROTTLE_SECONDS + 1)
	check(r3["providers"][0]["status"] == "OK" and open_notes(thr) == [], "after the interval the check runs again")
	r4 = PST.run_throttled([entry("claude", remaining=None)], [row("claude")], thr, state, NOW + PST.THROTTLE_SECONDS + 2, force=True)
	check(r4["providers"][0]["status"] == "GAP", "force bypasses the throttle")

print("%d failure(s)" % len(failures))
sys.exit(1 if failures else 0)
