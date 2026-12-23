#!/usr/bin/env python3
"""A 90-second offline tour of the kit: one task, one question, two sessions.

Run:  python3 -I examples/tour.py

The events below are invented. They are rendered with the same function as `master.py t-trace` (task_trace.render), so the
output has the shape of a real trace. Nothing is read from or written to your home folder or any project, no provider is
needed, and the process needs no network. Each step names the kit file that does the work in a real project.
"""
import importlib.util
import os
import sys
import types

KIT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "session-master-kit")

# (time, kind, id, event, fields): the ledger rows a real project would hold in docs/ledger.jsonl.
EVENTS = [
	("2031-03-04T09:00:00", "t", 1, "add", {"title": "Export report as CSV", "text": "Add a CSV export to the report page.", "source": "tour"}),
	("2031-03-04T09:05:00", "t", 1, "tokens", {"agent": "csv-export-a", "model": "model-mid", "tokens": 41000}),
	("2031-03-04T09:20:00", "t", 1, "block", {"on": ["Q1"], "reason": "needs a decision on the column separator"}),
	("2031-03-04T09:20:30", "q", 1, "add", {"text": "Comma or semicolon as the separator?", "task": 1, "blocks": [1]}),
	("2031-03-04T09:21:00", "q", 1, "asked", {"text": "Comma or semicolon as the separator?"}),
	("2031-03-05T08:30:00", "q", 1, "answer", {"text": "Semicolon, because our users open the file in a spreadsheet with a European locale."}),
	("2031-03-05T08:31:00", "t", 1, "tokens", {"agent": "csv-export-b", "model": "model-mid", "tokens": 63000}),
	("2031-03-05T08:55:00", "t", 1, "check", {"scope": "targeted", "outcome": "pass", "tests": 14}),
	("2031-03-05T09:00:00", "t", 1, "merge", {"agent": "csv-export-b", "files": 2, "plus": 88, "minus": 3, "paths": ["report/export.py", "tests/test_export.py"]}),
	("2031-03-05T09:05:00", "t", 1, "done", {"text": "CSV export added, semicolon separator."}),
]
PROCS = [
	{"kind": "agent", "agent": "csv-export-a", "tasks": [1], "added": "2031-03-04 09:05:00", "ended": "2031-03-04 09:21:00"},
	{"kind": "agent", "agent": "csv-export-b", "tasks": [1], "added": "2031-03-05 08:31:00", "ended": "2031-03-05 09:04:00"},
]
# (first event index, last event index + 1, headline, kit file that does it)
STEPS = [
	(0, 2, "A task is added and an agent starts on it", "session-master-kit/ledger.py (append-only ledger), session-master-kit/agent_run.py"),
	(2, 5, "The agent is blocked and a question is asked", "session-master-kit/smk/cli/item_commands.py (t-block, q-add)"),
	(5, 6, "The decision arrives; the first session is already gone", "session-master-kit/smk/session/inbox.py (inbox), session-master-kit/ledger.py"),
	(6, 10, "A second session finishes the task", "session-master-kit/copies.py (merge-copies), session-master-kit/ledger.py"),
]


def _load(name, stub):
	"""Load kit module NAME from the kit folder with M = STUB, without writing bytecode."""
	spec = importlib.util.spec_from_file_location("tour_" + name, os.path.join(KIT, name + ".py"))
	mod = importlib.util.module_from_spec(spec)
	mod.M = stub
	if name == "ledger":	# the ledger loads the package smk through the kit loader: the tour must not write its compiled-code cache
		loader = sys.modules.get("smk_kit_loader")
		if loader is None:
			loader = types.ModuleType("smk_kit_loader")
			loader.__file__ = os.path.join(KIT, "kit_loader.py")
			with open(os.path.join(KIT, "kit_loader.py"), encoding="utf-8") as f:
				exec(compile(f.read(), os.path.join(KIT, "kit_loader.py"), "exec"), loader.__dict__)
			sys.modules["smk_kit_loader"] = loader
		loader.CACHE_WRITES = False
	spec.loader.exec_module(mod)
	return mod


def _stub():
	"""Return the small stand-in for master.py that task_trace needs: no state folder, no project, no status files, only the ledger helpers."""
	stub = types.SimpleNamespace(REPO=os.path.join(os.sep, "tour-has-no-project"), STATE=os.path.join(os.sep, "tour-has-no-state"),
	                             TOOLING={}, CONFIG={}, PROJECTS={}, status_dirs=list, entry_key=lambda entry: "home")
	cache = {}
	stub._submod = lambda name: cache.get(name) or cache.setdefault(name, _load(name, stub))
	return stub


def events(rows=EVENTS):
	"""Return EVENTS as ledger dicts."""
	return [dict(fields, ts=ts, kind=kind, id=ident, event=event) for ts, kind, ident, event, fields in rows]


def _timeline(trace_mod, evs, count):
	"""Timeline rows of the first COUNT events; an agent counts once its start time has passed."""
	until = evs[count - 1]["ts"].replace("T", " ")
	return trace_mod.trace(1, evs[:count], [dict(p, ended=p["ended"] if p["ended"] <= until else "") for p in PROCS if p["added"] <= until])["timeline"]


def tour(out=None):
	"""Print the tour to OUT (default stdout); return the final trace dict."""
	out = out or sys.stdout
	sys.dont_write_bytecode = True
	trace_mod = _load("task_trace", _stub())
	evs = events()
	out.write("Session Master Kit tour: invented events, rendered by task_trace.render (the code behind `master.py t-trace 1`).\n")
	for number, (lo, hi, headline, code) in enumerate(STEPS, 1):
		out.write("\nStep %d. %s\n  code: %s\n" % (number, headline, code))
		seen = [tuple(r.values()) for r in _timeline(trace_mod, evs, lo)] if lo else []
		for row in _timeline(trace_mod, evs, hi):
			if tuple(row.values()) in seen:
				continue
			out.write("  %s  %s  %s\n" % (row["time"], row["kind"], row["text"]))
	final = trace_mod.trace(1, evs, PROCS)
	out.write("\nThe whole history, as `master.py t-trace 1` prints it (code: session-master-kit/task_trace.py):\n\n")
	out.write(trace_mod.render(final) + "\n")
	return final


if __name__ == "__main__":
	tour()
