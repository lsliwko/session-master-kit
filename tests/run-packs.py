#!/usr/bin/env python3
"""Select test packs and report their results. Both platform launchers call this file."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest

ROOT = Path(__file__).resolve().parents[1]
_GATE = str(ROOT / "session-master-kit" / "kit_loader.py")	# its Python 3.12+ gate starts this run again with a newer Python
if os.path.isfile(_GATE):	# a test-only checkout may not carry it
	exec(compile(Path(_GATE).read_bytes(), _GATE, "exec"), {"__name__": "smk_python_gate", "__file__": _GATE})
PYTHON =[sys.executable, "-I", "-B", "-X", "utf8"]
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("SESSION_MASTER_SERVER", "off")	# writes run in-process; the server checks turn it on for their own copy
sys.path.insert(0, str(ROOT / "session-master-kit"))
from smk.base import platform_compat as pc  # noqa: E402
sys.path.pop(0)
sys.path.insert(0, str(ROOT / "tests"))
sys.SMK_TEST_USES_REAL_STATE = True	# records pack timings in the checkout's state; reads SMK_AGENT_WORK
import kit as tkit  # noqa: E402
sys.path.pop(0)


def record_timings(records):
	"""Send completed pack results to an already claimed checkout's dashboard state in one pass."""
	kit = ROOT / "session-master-kit"
	spec = importlib.util.spec_from_file_location("smk_pack_loader", kit / "kit_loader.py")
	loader = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(loader)
	loader.CACHE_WRITES = False
	sys.modules.setdefault("smk_kit_loader", loader)
	providers = loader.load("session_master_providers", str(kit / "providers" / "__init__.py"))
	history = loader.load("session_master_run_history", str(kit / "run_history.py"))
	config = providers.load_config(str(ROOT), str(kit))
	state = providers.state_dir(str(ROOT), config)
	owner = providers.state_owner(state)
	if not owner or providers.PC.path_key(os.path.realpath(owner)) != providers.PC.path_key(os.path.realpath(ROOT)):
		return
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


def stream_lines(proc, stream, timeout, cancel=None):
	"""Read complete log lines without blocking on a silent child or an inherited output pipe."""
	deadline = time.monotonic() + timeout
	while proc.poll() is None:
		remaining = deadline - time.monotonic()
		if remaining <= 0 or cancel and cancel.is_set():
			raise subprocess.TimeoutExpired(proc.args, timeout)
		try:
			proc.wait(timeout=min(0.1, remaining))
		except subprocess.TimeoutExpired:
			pass
		while time.monotonic() < deadline:
			pos = stream.tell()
			line = stream.readline()
			if not line.endswith(b"\n"):
				stream.seek(pos)
				break
			yield line
	yield from stream


def suite(pack, timeout=7200, jobs=None, barrier=None, cancel=None):
	"""Stream the existing suites. Only unindented result lines count towards the pack total."""
	counts = Counter()
	if pack == "integration":
		cmd = PYTHON + ["tests/integration/run.py", "--verbose"]
		if barrier:
			cmd.extend(["--wait-for", str(barrier)])
	elif pc.is_windows():
		print("SKIP tests/default/test-kit.sh shell checks: require POSIX and Bash", flush=True)
		counts["SKIP"] += 1
		cmd = PYTHON + ["tests/run-parallel.py", "--windows", "--verbose"]
	else:
		cmd = ["bash", "tests/default/test-kit.sh"]
	if jobs:
		cmd.extend(["--jobs", str(jobs)])
	env = tkit.agent_env().clean(os.environ)[0]
	for key in ("TEST_KIT_ONLY_FILE", "MASTER_TASKS_FILE", "MASTER_QUESTIONS_FILE", "MASTER_LEDGER_FILE",
	            "SESSION_MASTER_PROJECT_DIR", "SESSION_MASTER_STATE_ROOT", "SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR"):
		env.pop(key, None)
	with tempfile.TemporaryDirectory() as tmp:
		env.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp)
		log = Path(tmp) / "pack.log"
		with log.open("wb") as output, log.open("rb") as stream:
			proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=output, stderr=subprocess.STDOUT, **pc.group_kwargs())
			try:
				for raw in stream_lines(proc, stream, timeout, cancel):
					line = raw.decode("utf-8", "replace").rstrip("\r\n")
					print(line, flush=True)
					status = line.partition(" ")[0]
					if status in ("PASS", "FAIL", "SKIP"):
						counts[status] += 1
					elif pack == "integration" and status == "TOTAL":
						# Failure details can contain their own unindented PASS or FAIL lines.
						total = re.fullmatch(r"TOTAL (\d+) PASS, (\d+) FAIL, (\d+) SKIP", line)
						if total:
							counts = Counter(dict(zip(("PASS", "FAIL", "SKIP"), map(int, total.groups()))))
			except subprocess.TimeoutExpired:
				print("FAIL %s timeout after %s s" % (pack, timeout))
				counts["FAIL"] += 1
			finally:
				if proc.returncode is None:
					# Give the pack supervisor time to reap its own workers.
					pc.kill_tree(proc, grace=1)
					proc.wait()
	if not counts["FAIL"] and (proc.returncode or not counts["PASS"] + counts["SKIP"]):
		print("FAIL %s runner exited with code %d without a complete result" % (pack, proc.returncode))
		counts["FAIL"] += 1
	return counts


def worker_dir():
	"""Find the worker root, shared by all checkouts and invocations of that worker."""
	explicit = os.environ.get("SMK_AGENT_WORK")
	if explicit:
		return Path(explicit).expanduser().resolve()
	for path in (ROOT, Path.cwd()):
		parts = path.resolve().parts
		for i in range(len(parts) - 2, -1, -1):
			if parts[i] == "agents":
				return Path(*parts[:i + 2])
	return None


def mac_full_guard(work, integration=False, modules=""):
	"""Refuse expensive macOS worker runs before starting any test."""
	if work and sys.platform == "darwin" and (integration or modules == "all") and os.environ.get("SMK_ALLOW_MAC_FULL") != "1":
		print("Full integration or all-module coverage in a macOS agent work directory requires SMK_ALLOW_MAC_FULL=1.", file=sys.stderr)
		return 2
	return 0


def reserve_full_run(work):
	"""Atomically reserve one of two full pack starts for this worker, even across concurrent invocations."""
	if not work or os.environ.get("SMK_ALLOW_FULL_PACKS") == "1":
		return 0
	for slot in (1, 2):
		try:
			(work / (".smk-full-pack-%d" % slot)).mkdir()
			return 0
		except FileExistsError:
			continue
		except OSError as exc:
			print("Cannot reserve a full pack run: %s" % exc, file=sys.stderr)
			return 2
	print("Worker full pack limit reached (2 starts). Use targeted tests or set SMK_ALLOW_FULL_PACKS=1.", file=sys.stderr)
	return 2


def coverage_guard(modules, jobs, command):
	"""Validate coverage options before coverage discovery or environment setup."""
	integration = not command or "--integration" in command or any(
		a == "--pack" and b == "integration" for a, b in zip(command, command[1:]))
	smoke_only = "--smoke" in command or any(a == "--pack" and b == "smoke" for a, b in zip(command, command[1:]))
	full = integration or modules == "all" or (
		"--only" not in command and not any(a.startswith("--only=") for a in command)
		and not smoke_only and any(Path(a).name in ("run-packs.py", "run-parallel.py", "test-kit.sh")
		                                      for a in command))
	serial = jobs == "1" or "--jobs=1" in command or any(a == "--jobs" and b == "1" for a, b in zip(command, command[1:]))
	if full and serial and os.environ.get("SMK_ALLOW_SERIAL_COVERAGE") != "1":
		print("Full coverage with --jobs 1 requires SMK_ALLOW_SERIAL_COVERAGE=1.", file=sys.stderr)
		return 2
	return mac_full_guard(worker_dir(), integration, modules)


def main(args):
	"""Overlap independent packs within one device budget and record history in pack order."""
	args = list(args)
	tmpfs = "--tmpfs" in args
	if tmpfs:
		args.remove("--tmpfs")
	jobs = None
	if "--jobs" in args:
		i = args.index("--jobs")
		if i + 1 >= len(args) or not args[i + 1].isdigit() or not 1 <= int(args[i + 1]) <= 99:
			print("--jobs needs an integer from 1 to 99", file=sys.stderr)
			return 2
		jobs = int(args[i + 1])
		del args[i:i + 2]
	packs = {(): ("smoke", "default"), ("--smoke",): ("smoke",),
	         ("--integration",): ("smoke", "default", "integration")}.get(tuple(args))
	if len(args) == 2 and args[0] == "--pack" and args[1] in ("smoke", "default", "integration"):
		packs = (args[1],)
	if packs is None:
		print("usage: run-packs.py [--jobs N] [--tmpfs] [--smoke | --integration | --pack NAME]", file=sys.stderr)
		return 2
	work = worker_dir()
	if mac_full_guard(work, "integration" in packs):
		return 2
	if any(name != "smoke" for name in packs) and reserve_full_run(work):
		return 2
	if not jobs and len(packs) > 1:
		jobs = tkit.worker_count()
	with tkit.test_temp_storage(tmpfs and any(name != "smoke" for name in packs)):
		return run_packs(packs, jobs)


def run_packs(packs, jobs):
	"""Run all selected packs before releasing their shared temporary storage."""
	cancel = threading.Event()

	def run(name, slots, barrier):
		"""Keep counting the other packs on failure."""
		print("== %s ==" % name, flush=True)
		started = datetime.now(timezone.utc).isoformat(timespec="seconds")
		start = time.monotonic()
		try:
			counts = smoke() if name == "smoke" else suite(name, jobs=slots, barrier=barrier, cancel=cancel)
		except Exception:
			traceback.print_exc()
			counts = Counter(FAIL=1)
		duration = time.monotonic() - start
		print("%s: %d PASS, %d FAIL, %d SKIP (%.2fs)" %
		      (name, counts["PASS"], counts["FAIL"], counts["SKIP"], duration), flush=True)
		return name, started, duration, counts

	if len(packs) == 1 or jobs == 1:
		records = [run(name, jobs, None) for name in packs]
	else:
		with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=min(len(packs), jobs)) as pool:
			barrier = Path(tmp) / "other-packs"
			barrier.touch()
			shared = "integration" in packs
			default_jobs = max(1, jobs // 3) if shared else jobs
			futures = [pool.submit(run, "smoke", None, None), pool.submit(run, "default", default_jobs, None)]
			if shared:
				futures.append(pool.submit(run, "integration", jobs - default_jobs, barrier))
			try:
				records = [f.result() for f in futures[:2]]
				barrier.unlink()
				records.extend(f.result() for f in futures[2:])
			finally:
				cancel.set()
	failed = any(row[3]["FAIL"] for row in records)
	if not any(os.environ.get(key, "").lower() in ("1", "true", "yes") for key in ("CI", "GITHUB_ACTIONS")):
		try:
			record_timings(records)
		except (OSError, ValueError) as ex:
			print("WARNING: could not save test pack timings: %s" % ex, file=sys.stderr)
	return int(failed)


if __name__ == "__main__":
	pc.on_stop_signals(lambda signum, frame: sys.exit(128 + signum))
	if len(sys.argv) >= 4 and sys.argv[1] == "--coverage-guard":
		sys.exit(coverage_guard(sys.argv[2], sys.argv[3], sys.argv[4:]))
	sys.exit(main(sys.argv[1:]))
