#!/usr/bin/env python3
"""Select test packs and report their results. Both platform launchers call this file."""
from collections import Counter
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback
import unittest

ROOT = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-I", "-X", "utf8"]


def record_timings(records):
	"""Send completed pack results to the checkout's dashboard state in one pass."""
	kit = ROOT / "session-master-kit"
	spec = importlib.util.spec_from_file_location("smk_pack_loader", kit / "kit_loader.py")
	loader = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(loader)
	providers = loader.load("session_master_providers", str(kit / "providers" / "__init__.py"))
	history = loader.load("session_master_run_history", str(kit / "run_history.py"))
	config = providers.load_config(str(ROOT), str(kit))
	state = providers.state_dir(str(ROOT), config)
	registry = providers.project_registry(str(kit), config, state)
	for name, started, duration, counts in records:
		history.record_pack(providers.PC, state, name, started, duration, counts, registry.current() if registry else "home")


def smoke():
	"""Run every Python smoke test with the standard library."""
	tests = unittest.defaultTestLoader.discover(str(ROOT / "tests" / "smoke"), pattern="test*.py")
	if not tests.countTestCases():
		raise RuntimeError("no smoke tests discovered")
	result = unittest.TextTestRunner(verbosity=2).run(tests)
	for test, reason in result.skipped:
		print("SKIP %s: %s" % (test, reason))
	failures = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
	return Counter(PASS=max(0, result.testsRun - failures - len(result.skipped)), FAIL=failures, SKIP=len(result.skipped))


def suite(pack):
	"""Stream the existing suites. Only unindented result lines count towards the pack total."""
	counts = Counter()
	if pack == "integration":
		cmd = PYTHON + ["tests/integration/run.py", "--verbose"]
	elif os.name == "nt":
		print("SKIP tests/default/test-kit.sh shell checks: require POSIX and Bash", flush=True)
		counts["SKIP"] += 1
		cmd = PYTHON + ["tests/run-parallel.py", "--windows", "--verbose"]
	else:
		cmd = ["bash", "tests/default/test-kit.sh"]
	env = os.environ.copy()
	env.pop("TEST_KIT_ONLY_FILE", None)
	with subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
	                      encoding="utf-8", errors="replace") as proc:
		for line in proc.stdout:
			print(line, end="", flush=True)
			status = line.partition(" ")[0]
			if status in ("PASS", "FAIL", "SKIP"):
				counts[status] += 1
	if not counts["FAIL"] and (proc.returncode or not counts["PASS"] + counts["SKIP"]):
		print("FAIL %s runner exited with code %d without a complete result" % (pack, proc.returncode))
		counts["FAIL"] += 1
	return counts


def main(args):
	"""Run smoke first, then default and optionally integration, even after a failed pack."""
	packs = {(): ("smoke", "default"), ("--smoke",): ("smoke",),
	         ("--integration",): ("smoke", "default", "integration")}.get(tuple(args))
	if len(args) == 2 and args[0] == "--pack" and args[1] in ("smoke", "default", "integration"):
		packs = (args[1],)
	if packs is None:
		print("usage: tests.sh | tests.bat [--smoke | --integration | --pack NAME]", file=sys.stderr)
		return 2
	failed = False
	records = []
	for name in packs:
		print("== %s ==" % name, flush=True)
		started = datetime.now(timezone.utc).isoformat(timespec="seconds")
		start = time.monotonic()
		try:
			counts = smoke() if name == "smoke" else suite(name)
		except Exception:
			traceback.print_exc()
			counts = Counter(FAIL=1)
		duration = time.monotonic() - start
		print("%s: %d PASS, %d FAIL, %d SKIP (%.2fs)" %
		      (name, counts["PASS"], counts["FAIL"], counts["SKIP"], duration), flush=True)
		records.append((name, started, duration, counts))
		failed |= bool(counts["FAIL"])
	try:
		record_timings(records)
	except (OSError, ValueError) as ex:
		print("WARNING: could not save test pack timings: %s" % ex, file=sys.stderr)
	return int(failed)


if __name__ == "__main__":
	sys.exit(main(sys.argv[1:]))
