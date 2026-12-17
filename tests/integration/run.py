#!/usr/bin/env python3
"""Integration checks for external dependencies, long tests and timing-sensitive scenarios (real sockets, process lifetimes, deadlines and load).

Run by hand on a developer machine before every release; NOT part of tests/test-kit.sh and NOT run by CI.
Usage: python3 -I tests/integration/run.py [--list] [--only NAME[,NAME]] [--json] [--timeout S] [--project DIR]
One line per check: `PASS|FAIL|SKIP name: detail`, then a total; exit 1 on any FAIL.
Checks are discovered from `check_*.py` modules in this folder: each exposes CHECKS = [(name, func), ...], func() -> (status, detail)
with status PASS|FAIL|SKIP (an exception or timeout is a FAIL). Helpers: itlib.py.
SKIP = the dependency is not installed or not configured here (the reason is printed); a configured dependency that fails is a FAIL.
Read-only against real services: no paid calls, no credential files read by the checks, no network writes. Every spawned process is
killed afterwards; all state lives in a temp folder. --project DIR (or $SESSION_MASTER_PROJECT_DIR) picks the project whose
configuration (ollama_host, helper_llm, enabled providers) is probed; default: this kit checkout.
"""
import argparse
import glob
import importlib
import json
import os
import shutil
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import itlib  # noqa: E402

CHECKS = []


def discover():
	"""Import every check_*.py next to this file and collect its CHECKS; a module that fails to import becomes one FAIL check."""
	for path in sorted(glob.glob(os.path.join(HERE, "check_*.py"))):
		mod_name = os.path.basename(path)[:-3]
		try:
			mod = importlib.import_module(mod_name)
			found = list(mod.CHECKS)
		except Exception as ex:
			CHECKS.append((mod_name, lambda ex=ex: ("FAIL", "module failed to load: %s: %s" % (type(ex).__name__, ex))))
			continue
		for name, fn in found:
			if any(name == n for n, _ in CHECKS):
				CHECKS.append((name + "#dup", lambda name=name: ("FAIL", "duplicate check name " + name)))
			else:
				CHECKS.append((name, fn))


def run_one(name, fn, timeout):
	"""Run one check in a thread with a time limit; return (status, detail)."""
	box = {}

	def work():
		"""Thread body: store the check result or the failure."""
		try:
			st, detail = fn()
			box["r"] = (st if st in ("PASS", "FAIL", "SKIP") else "FAIL", str(detail))
		except itlib.Skip as ex:
			box["r"] = ("SKIP", str(ex))
		except AssertionError as ex:
			box["r"] = ("FAIL", str(ex))
		except Exception as ex:
			box["r"] = ("FAIL", "%s: %s" % (type(ex).__name__, ex))
	# A sandboxed check owns its process group. Let it reap the children before returning.
	if hasattr(fn, "process_timeout"):
		if timeout is not None:
			fn.process_timeout = timeout
		work()
		return box["r"]
	timeout = getattr(fn, "time_limit", 60) if timeout is None else timeout	# a check may carry its own limit (the browser run takes about two minutes)
	t = threading.Thread(target=work, daemon=True)
	t.start()
	t.join(timeout)
	return box.get("r") or ("FAIL", "timeout after %d s" % timeout)


def main():
	"""Parse the arguments, run the selected checks, print the table and return the exit code."""
	ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
	ap.add_argument("--list", action="store_true")
	ap.add_argument("--only")
	ap.add_argument("--json", action="store_true")
	ap.add_argument("--verbose", action="store_true", help="show the output of each sandboxed scenario")
	ap.add_argument("--timeout", type=int, default=None)
	ap.add_argument("--project")
	a = ap.parse_args()
	itlib.VERBOSE = a.verbose and not a.json
	itlib.configure(a.project or os.environ.get("SESSION_MASTER_PROJECT_DIR") or itlib.ROOT)
	discover()
	names = [n for n, _ in CHECKS]
	if a.list:
		print("\n".join(names))
		shutil.rmtree(itlib.TMP, ignore_errors=True)
		return 0
	if a.only:
		want = [w.strip() for w in a.only.split(",") if w.strip()]
		unknown = [w for w in want if w not in names]
		if unknown:
			print("unknown check(s): " + ", ".join(unknown), file=sys.stderr)
			shutil.rmtree(itlib.TMP, ignore_errors=True)
			return 2
	else:
		want = names
	results = []
	try:
		for name, fn in CHECKS:
			if name in want:
				t0 = time.time()
				st, detail = run_one(name, fn, a.timeout)
				results.append({"name": name, "status": st, "detail": detail, "seconds": round(time.time() - t0, 1)})
				if not a.json:
					print("%s %s: %s (%.1fs)" % (st, name, detail, results[-1]["seconds"]), flush=True)
	finally:
		for p in itlib.PROCS:
			itlib.kill(p)
		shutil.rmtree(itlib.TMP, ignore_errors=True)
	n = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "FAIL", "SKIP")}
	if a.json:
		print(json.dumps({"results": results, "total": n}, indent=1))
	else:
		print("TOTAL %d PASS, %d FAIL, %d SKIP" % (n["PASS"], n["FAIL"], n["SKIP"]))
	return 1 if n["FAIL"] else 0


if __name__ == "__main__":
	sys.exit(main())
