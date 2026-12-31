#!/usr/bin/env python3
"""Integration checks for external dependencies, long tests and timing-sensitive scenarios (real sockets, process lifetimes, deadlines and load).

Run by hand on a developer machine before every release; NOT part of tests/test-kit.sh and NOT run by CI.
Usage: python3 -I tests/integration/run.py [--jobs N] [--list] [--only NAME[,NAME]] [--json] [--timeout S] [--project DIR] [--tmpfs]
One line per check: `PASS|FAIL|SKIP name: detail`, then a total; exit 1 on any FAIL.
Checks are discovered from `check_*.py` modules in this folder: each exposes CHECKS = [(name, func), ...], func() -> (status, detail)
with status PASS|FAIL|SKIP (an exception or timeout is a FAIL). Helpers: itlib.py.
SKIP = the dependency is not installed or not configured here (the reason is printed); a configured dependency that fails is a FAIL.
Read-only against real services: no paid calls, no credential files read by the checks, no network writes. Every spawned process is
killed afterwards; all state lives in a temp folder. --project DIR (or $SESSION_MASTER_PROJECT_DIR) picks the project whose
configuration (ollama_host, helper_llm, enabled providers) is probed; default: this kit checkout.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import glob
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
PROJECT_ENV = os.environ.get("SESSION_MASTER_PROJECT_DIR")	# read before the test helper drops the caller's folders
import itlib  # noqa: E402

sys.modules["smk_kit_loader"] = itlib.tkit.kit_loader()
sys.modules["smk_kit_loader"].CACHE_WRITES = False
from smk.base import platform_compat as pc  # noqa: E402

CHECKS = []
SOLO = {
	"live-agent-run": "a ready worker must announce itself within one second",
	"live-master-lock-edge": "checks renewal of a 0.3 second lease",
	"live-clock-skew": "checks a heartbeat across a simulated clock jump",
	"live-prompt-hook-deadline": "asserts the time box returns in under two seconds",
	"live-hook-handover": "bounds the waits of a hook call's hand-over in seconds",
	"live-hook-lock-wait": "compares hook and command lock deadlines",
	"live-lock-timeouts-and-hook-writes": "bounds hook and dashboard lock waits in seconds",
	"live-lock-lease": "a delayed heartbeat can expire the live lease",
	"live-state-files": "bounds the wait on a locked state file",
	"live-helper-llm": "requires a timeout response in under 1.8 seconds",
	"live-helper-clis": "checks the wall time of a hung helper",
	"live-guard-hook-install-retry": "requires a failing hook to return within five seconds",
	"live-maintenance-files": "bounds the time to remove 3000 directories",
	"live-dashboard-port": "requires a contiguous range of eight free ports",
}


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


def evaluate(fn):
	"""Normalize a check's return value and exceptions."""
	try:
		st, detail = fn()
		return st if st in ("PASS", "FAIL", "SKIP") else "FAIL", str(detail)
	except itlib.Skip as ex:
		return "SKIP", str(ex)
	except AssertionError as ex:
		return "FAIL", str(ex)
	except Exception as ex:
		return "FAIL", "%s: %s" % (type(ex).__name__, ex)


def serve(folder):
	"""Reuse shared fixtures across checks. Publish complete results separately from test output."""
	checks = dict(CHECKS)
	for line in sys.stdin:
		name, part = json.loads(line)
		fn = checks[name]
		result = evaluate(fn.shards[part] if part else fn)
		(folder / "pending").write_text(json.dumps(result), encoding="utf-8")
		(folder / "pending").replace(folder / "result")


class Worker:
	"""Run ordinary checks in an owned group. Start fresh after a timeout or crash."""

	proc = None

	def close(self, force=False):
		"""Reap the worker before the parent removes the worker's temporary directory."""
		if self.proc is None:
			return
		proc, self.proc = self.proc, None
		try:
			proc.stdin.close()
		except BrokenPipeError:
			pass
		if not force:
			try:
				proc.wait(timeout=25)
				return
			except subprocess.TimeoutExpired:
				pass
		pc.kill_tree(proc)
		proc.wait()

	def run_one(self, name, fn, timeout, part=None):
		"""Keep existing sandbox deadlines and supervise all other checks from the parent."""
		if hasattr(fn, "process_timeout"):
			if timeout is not None:
				fn.process_timeout = timeout
			return evaluate(fn)
		if timeout is None:
			timeout = getattr(fn, "time_limit", {"gate": 1200, "project_lists": 600, "script-runs": 450}.get(name, 300))
		if self.proc is None:
			tmp = tempfile.mkdtemp(dir=itlib.TMP)
			home = os.path.join(tmp, "home")
			os.mkdir(home)
			env = dict(itlib.tkit.agent_env().clean(os.environ)[0], TMPDIR=tmp, TEMP=tmp, TMP=tmp, HOME=home, USERPROFILE=home,
			           SESSION_MASTER_DASHBOARD_START_PORT=str(itlib.free_port()))
			for key in ("SESSION_MASTER_DIR", "SESSION_MASTER_STATE_ROOT", "CLAUDE_MASTER_DIR", "MASTER_LEDGER_FILE",
			            "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "CLAUDE_PROJECT_DIR"):
				env.pop(key, None)
			if "check_dashboard_equal" in sys.modules:
				env.setdefault("SMK_REFERENCE_KIT", sys.modules["check_dashboard_equal"].REFERENCE)
			self.result = Path(tmp) / "result"
			cmd = [sys.executable, "-I", "-B", "-X", "utf8", __file__, "--worker", tmp, "--project", itlib.PROJECT]
			if itlib.VERBOSE:
				cmd.append("--verbose")
			self.proc = subprocess.Popen(cmd, env=env,
			                             stdin=subprocess.PIPE, stdout=None if itlib.VERBOSE else subprocess.DEVNULL,
			                             **pc.group_kwargs())
		try:
			self.proc.stdin.write((json.dumps([name, part]) + "\n").encode("ascii"))
			self.proc.stdin.flush()
			deadline = time.monotonic() + timeout
			while not self.result.exists():
				if itlib.STOP.is_set():
					self.close(force=True)
					return "FAIL", "interrupted"
				if self.proc.poll() is not None:
					self.close()
					return "FAIL", "worker exited without a result"
				if time.monotonic() >= deadline:
					self.close(force=True)
					return "FAIL", "timeout after %d s" % timeout
				time.sleep(0.02)
			result = json.loads(self.result.read_text(encoding="utf-8"))
			self.result.unlink()
			return result
		except BrokenPipeError:
			self.close(force=True)
			return "FAIL", "worker pipe closed"
		except BaseException:
			self.close(force=True)
			raise


def plan(selected):
	"""Split independent replays and layouts. Browser topics deliberately report on one shared visit."""
	times = itlib.tkit.timings("integration")
	batches = {}
	for name, fn in selected:
		for part in getattr(fn, "shards", [None]):
			key = getattr(fn, "fixture_group", (name, part))
			batches.setdefault(key, []).append((name, fn, part))

	def cost(batch):
		"""Estimate seconds per part, using full replay time for each ledger side."""
		return sum(times.get(n, 0) / (1 if hasattr(f, "merge") else len(getattr(f, "shards", [None])))
		           for n, f, _ in batch)

	return sorted(batches.values(), key=cost, reverse=True)


def execute(batch, timeout):
	"""Own a process per independent fixture and always reap it before releasing its slot."""
	worker = Worker()
	rows = []
	try:
		for name, fn, part in batch:
			itlib.tkit.wait_for_capacity(itlib.STOP.is_set)
			if itlib.STOP.is_set():
				break
			start = time.monotonic()
			try:
				status, detail = worker.run_one(name, fn, timeout, part)
			except Exception as ex:
				status, detail = "FAIL", "runner error: %r" % ex
			rows.append((name, fn, part, status, detail, start, time.monotonic()))
	finally:
		worker.close()
		if hasattr(worker, "result"):
			shutil.rmtree(worker.result.parent, ignore_errors=True)
	return rows


def combine(fn, parts):
	"""A failed part fails the check. Do not compare a partial or skipped replay."""
	if all(st == "SKIP" for st, _ in parts.values()) and len(set(map(tuple, parts.values()))) == 1:
		return next(iter(parts.values()))
	for status in ("FAIL", "SKIP"):
		errors = [(key + ": " if key else "") + detail for key, (st, detail) in parts.items() if st == status]
		if errors:
			return status, " | ".join(dict.fromkeys(errors))
	if hasattr(fn, "merge"):
		return evaluate(lambda: fn.merge({key: detail for key, (_, detail) in parts.items()}))
	return next(iter(parts.values()))


def run_checks(selected, args):
	"""Report completed checks immediately and return results in discovery order."""
	itlib.STOP.clear()
	results, pending, first, last = {}, {}, {}, {}

	def record(rows):
		"""Count a sharded check exactly once, measuring elapsed time across all its parts."""
		for name, fn, part, status, detail, start, end in rows:
			first[name] = min(first.get(name, start), start)
			last[name] = max(last.get(name, end), end)
			parts = pending.setdefault(name, {})
			parts[part] = (status, detail)
			if len(parts) != len(getattr(fn, "shards", [None])):
				continue
			st, detail = combine(fn, pending.pop(name))
			seconds = round(last[name] - first[name], 1)
			results[name] = {"name": name, "status": st, "detail": detail, "seconds": seconds}
			if not args.json:
				print("%s %s: %s (%.1fs)" % (st, name, detail, seconds), flush=True)

	pool = ThreadPoolExecutor(args.jobs)
	try:
		futures = [pool.submit(execute, batch, args.timeout)
		           for batch in plan([(n, f) for n, f in selected if n not in SOLO])]
		for future in as_completed(futures):
			record(future.result())
		while args.wait_for and args.wait_for.exists():
			time.sleep(0.1)
		for batch in plan([(n, f) for n, f in selected if n in SOLO]):
			record(execute(batch, args.timeout))
	finally:
		itlib.STOP.set()
		pool.shutdown()
	return [results[n] for n, _ in selected]


def main():
	"""Parse the arguments, run the selected checks, print the table and return the exit code."""
	ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
	ap.add_argument("--list", action="store_true")
	ap.add_argument("--only")
	ap.add_argument("--json", action="store_true")
	ap.add_argument("--verbose", action="store_true", help="show the output of each sandboxed scenario")
	ap.add_argument("--timeout", type=int, default=None)
	ap.add_argument("--project")
	ap.add_argument("--jobs", type=int, default=itlib.tkit.worker_count())
	ap.add_argument("--tmpfs", action="store_true", help="use RAM-backed temporary storage when available")
	ap.add_argument("--wait-for", type=Path, help=argparse.SUPPRESS)
	ap.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
	a = ap.parse_args()
	if a.jobs < 1:
		ap.error("--jobs must be positive")
	with itlib.tkit.test_temp_storage(a.tmpfs and not a.worker and not a.list):
		return run_selected(a)


def run_selected(a):
	"""Create the integration state and discover fixtures inside the selected temporary storage."""
	try:
		itlib.VERBOSE = a.verbose and not a.json
		itlib.configure(a.project or PROJECT_ENV or itlib.ROOT)
		discover()
		names = [n for n, _ in CHECKS]
		if a.list:
			print("\n".join(names))
			return 0
		if a.only:
			want = [w.strip() for w in a.only.split(",") if w.strip()]
			unknown = [w for w in want if w not in names]
			if unknown:
				print("unknown check(s): " + ", ".join(unknown), file=sys.stderr)
				return 2
		else:
			want = names
		if a.worker:
			return serve(a.worker)
		results = run_checks([(n, f) for n, f in CHECKS if n in want], a)
	finally:
		for p in itlib.PROCS:
			itlib.kill(p)
		if itlib.TMP:
			shutil.rmtree(itlib.TMP, ignore_errors=True)
	n = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "FAIL", "SKIP")}
	if a.json:
		print(json.dumps({"results": results, "total": n}, indent=1))
	else:
		print("TOTAL %d PASS, %d FAIL, %d SKIP" % (n["PASS"], n["FAIL"], n["SKIP"]))
	return 1 if n["FAIL"] else 0


if __name__ == "__main__":
	pc.on_stop_signals(lambda signum, frame: sys.exit(128 + signum))
	sys.exit(main())
