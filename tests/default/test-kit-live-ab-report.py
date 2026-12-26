#!/usr/bin/env python3
"""benchmark/live_ab.py report (any OS, stdlib only, no model calls): a run that timed out or returned no readable result counts as a
failed run of its arm, and its missing usage does not change the token and cost means.
Usage: python3 test-kit-live-ab-report.py KIT_PROJECT_ROOT"""
import os
import runpy
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
render = runpy.run_path(os.path.join(SRC, "benchmark", "live_ab.py"))["render"]
META = {"model": "haiku", "tasks": 1, "repeats": 5, "kit_docs": True, "spent": 0.8, "max_usd": 5.0, "task_ids": ["find-function"]}


def run(arm, repeat, success=True, error=None):
	"""Return one recorded run; a run with ERROR has no usage, as run_once and main record it."""
	rec = {"task": "find-function", "arm": arm, "repeat": repeat, "wall_s": 1.0}
	if error:
		return dict(rec, ok=False, error=error)
	return dict(rec, ok=True, success=success, input=100, cache_creation=0, cache_read=1000, output=50, cost_usd=0.1, turns=2)


def row(runs, label):
	"""Return the cells of the first table row of the arm LABEL ("All tasks")."""
	line = next(x for x in render(runs, META).splitlines() if x.startswith("| %s |" % label))
	return [c.strip() for c in line.strip("|").split("|")]


A = [run("A", i) for i in range(1, 6)]
B = [run("B", i) for i in range(1, 4)] + [run("B", 4, error="timeout after 300s"), run("B", 5, error="unparsable output (exit 1): ")]
got = row(A + B, "B kit")
ok(got[1:3] == ["5", "3/5"], "two runs with errors count as started and failed", str(got))
ok(got[7].startswith("0.1000 "), "the cost mean covers only runs with usage", str(got))
ok(row(A + B, "A no kit")[1:3] == ["5", "5/5"], "an arm without errors keeps its count")
got = row(A + [run("B", i, error="timeout after 300s") for i in range(1, 6)], "B kit")
ok(got[1:4] == ["5", "0/5", "-"], "an arm whose runs all time out shows 0/5, not an empty row", str(got))
ok(row(A, "B kit")[1:3] == ["0", "-"], "an arm that never started stays empty")
ok(row([run("A", 1, success=False)], "A no kit")[1:3] == ["1", "0/1"], "a wrong answer is still a failure")

print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
