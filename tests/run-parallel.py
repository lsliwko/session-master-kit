#!/usr/bin/env python3
"""Parallel runner for the kit's Python test files (stdlib only, Python 3.8+, macOS / Linux / Windows).

Every test file runs in its own sandbox folder: a copy of the kit checkout, its own state folder, home folder and temp folder, a fake
`claude` that exits 1, and the environment variables tests/test-kit.sh exports. The sandbox is deleted when the file ends, also after
a failure, a timeout, Ctrl-C or SIGTERM; the next run removes what a killed run left. Default checks are discovered in tests/default/.
An explicit --suite can still supply a custom shell fixture.

Usage:
  run-parallel.py --default-jobs                       print the worker count for this device
  run-parallel.py --run-folder PID                     create the temp folder of a test run and print its path (used by test-kit.sh)
  run-parallel.py [--kit ROOT] [--jobs N] [--timeout S] [--only a.py,b.py] [--windows] [--out DIR]
    --out DIR   write DIR/<file>.out and DIR/<file>.rc (rc is written last)
    --windows   run only the files that do not need POSIX tools (NOT_PORTABLE lists the others with the reason)
    --tmpfs     opt into RAM-backed temporary storage, falling back to normal disk
Without --out the results print as `PASS file` / `FAIL file` lines (failures with their output) and the exit code is 0 only when
every file passed.
"""
import argparse
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
sys.path.insert(0, HERE)
import kit as tkit  # noqa: E402
sys.path.pop(0)
pc = tkit.load("platform_compat")
ORPHAN_S = 3600  # age from which a run folder without a process id counts as left over
DEFAULT_TIMEOUT = 600  # seconds per file: a hang fails that file instead of the whole run

# Files that cannot share the machine with other files: they run one after another after the parallel batch (reason each).
SOLO = {}

TIMINGS = tkit.timings("default")
SLOW_FIRST = sorted(TIMINGS, key=TIMINGS.get, reverse=True)
SHARDS = {"test-kit-" + name + ".py": 2 for name in (
	"search-ways", "search-mcp", "doc-search", "code-search", "copies-refresh", "compact",
	"agent-run", "cli-help-inbox-and-agent-watchdog", "session-stats-search-and-context-cap",
)}

# Windows exclusions. The real Windows checks are split between smoke and integration.
NOT_PORTABLE = {
	"test-kit-plugin-hooks-events-and-actions.py": "starts bash or a shell script",
	"test-kit-ledger-fields-and-task-reports.py": "starts bash or a shell script",
	"test-kit-agent-watch.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-agent-work-dir.py": "relies on Unix file modes, `sleep` or fcntl",
	"test-kit-ci-workflow.py": "starts bash or a shell script",
	"test-kit-cli-usage-and-brief-modes.py": "starts bash or a shell script",
	"test-kit-copies-edge.py": "starts bash or a shell script",
	"test-kit-copies.py": "starts bash or a shell script",
	"test-kit-crash-safety.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-session-stats-search-and-context-cap.py": "starts bash or a shell script",
	"test-kit-search-index-plugins-and-session-stats.py": "starts bash or a shell script",
	"test-kit-agent-registration-and-cli-validation.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-handover-skills.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-helper-clis.py": "relies on Unix file modes, `sleep` or fcntl",
	"test-kit-hooks-edge.py": "relies on Unix file modes, `sleep` or fcntl",
	"test-kit-host-telemetry.py": "relies on Unix file modes, `sleep` or fcntl",
	"test-kit-installer-merge.py": "relies on Unix file modes, `sleep` or fcntl",
	"test-kit-lock-lease.py": "starts bash or a shell script",
	"test-kit-master-lock-edge.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-shared-model-tiers-and-provider-paths.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-master-election-and-write-ownership.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-parallel-test-runner.py": "sends SIGTERM and starts bash",
	"test-kit-platform-compat.py": "starts bash or a shell script",
	"test-kit-provider-modules.py": "starts bash or a shell script",
	"test-kit-provider-quota-parsers.py": "starts bash or a shell script",
	"test-kit-python-calls.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-build-stale-quotes-statusline-and-cli.py": "starts bash or a shell script",
	"test-kit-file-claims-inbox-and-protected-paths.py": "reads or ends processes with ps / pkill / POSIX signals",
	"test-kit-aborted-suite-summary.py": "starts bash or a shell script",
	"test-kit-task-loop.py": "starts bash or a shell script",
	"test-kit-windows.py": "mock Windows paths, covered natively by the Windows smoke and integration checks",
	"test-kit-work-sweep.py": "relies on Unix file modes, `sleep` or fcntl",
	"test-task-loop-check.py": "starts bash or a shell script",
}


def annotations(name, output):
	"""Return the GitHub Actions annotation lines of the failed test file NAME: one `::error` for the file, one per traceback frame of
	NAME inside a test_ function, and a `::notice` for every other frame and every exception name (at most 30 lines)."""
	lines = ["::error file=tests/default/%s::%s failed" % (name, name)]
	for line in output.splitlines():
		m = re.search(r'File ".*[\\/]([\w-]+\.py)", line (\d+), in (\w+)', line)
		if m and m.group(1) == name and m.group(3).startswith("test_"):
			lines.append("::error file=tests/default/%s,line=%s::%s" % (name, m.group(2), m.group(3)))
		elif m:
			lines.append("::notice::%s line %s in %s" % m.groups())
		else:
			m = re.match(r"(\w+(?:Error|Exception|Timeout|Disconnect))[: ]", line)
			if m:
				lines.append("::notice::" + m.group(1))
	return lines[:30]


def default_jobs():
	"""Return the common device budget."""
	return tkit.worker_count()


def discover(kit):
	"""Every test*.py in tests/default runs with the copy containing it as its project."""
	folder = os.path.join(kit, "tests", "default")
	return [(name, ["-I"], []) for name in sorted(os.listdir(folder))
	        if name.startswith("test") and name.endswith(".py") and os.path.isfile(os.path.join(folder, name))]


def parse_suite(text):
	"""Return [(file name, flags, args)] for every `python3 [-flags] "$P/tests/X.py" ["$P"] [-v|--mock]` call in a custom suite.

	`"$P"` stays as the literal token and is replaced by the sandbox kit folder when the file runs. A file named twice keeps its first call."""
	call = re.compile(r'(?<![\w-])python3 ((?:-[A-Za-z] )*)"\$(?:P/tests|HERE)/([\w.-]+\.py)"((?: (?:"\$P"|--?[\w-]+))*)')
	seen, jobs = {os.path.basename(__file__)}, []  # this runner is no test
	for line in text.splitlines():
		if line.lstrip().startswith("#"):
			continue
		m = call.search(line)
		if not m or m.group(2) in seen:
			continue
		seen.add(m.group(2))
		jobs.append((m.group(2), m.group(1).split(), [a.strip('"') for a in m.group(3).split()]))
	return jobs


def _rmtree(path):
	"""Delete a folder tree; read-only entries are made writable first. Never raises."""
	def fix(func, p, _info):
		"""Make P writable and retry; FUNC is the os function that failed."""
		try:
			os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
			if func in (os.rmdir, os.unlink, os.remove):
				func(p)
			else:	# os.open / os.scandir / os.lstat: a folder without permissions; now readable
				shutil.rmtree(p, ignore_errors=True)
		except OSError:
			pass
	shutil.rmtree(path, onerror=fix)


_PROVIDER_LOCK = threading.Lock()


def _providers():
	"""Return the provider registry of this checkout (project identifier, process check)."""
	# Importing the registry replaces smk.providers in sys.modules. Live sandboxes start on different threads.
	with _PROVIDER_LOCK:
		if "smk_kit_loader" not in sys.modules:
			sys.modules["smk_kit_loader"] = tkit.kit_loader()
			sys.modules["smk_kit_loader"].CACHE_WRITES = False
		return sys.modules["smk_kit_loader"].providers(tkit.KIT)


def run_folder(root=None, pid=None):
	"""Create and return the folder that holds everything of one test run: smkt-<8 hex digits of the checkout>-XXXXXXXX in ROOT (default: the
	system temp folder), with the process id PID of the run (default: this process) in run.pid.

	First the folders of ended runs of the same checkout are removed (a killed run cannot do it itself); one without a process id is removed
	when it is older than ORPHAN_S. Folders of other checkouts and of running tests stay. The name is short because of the path limits of
	sockets and Windows, and neutral because tests find their own processes by command-line text."""
	P = _providers()
	root = root or tempfile.gettempdir()
	prefix = "smkt-%s-" % P.project_id(os.path.dirname(HERE))[-8:]
	for name in os.listdir(root):
		path = os.path.join(root, name)
		if not name.startswith(prefix) or os.path.islink(path):
			continue
		try:
			try:
				with open(os.path.join(path, "run.pid"), encoding="utf-8") as f:
					ended = not P.PC.pid_running(int(f.read()))
			except (FileNotFoundError, ValueError):
				ended = time.time() - os.path.getmtime(path) > ORPHAN_S
			if ended:
				_rmtree(path)
		except OSError:  # another user's folder, or a file in it is still open
			pass
	path = tempfile.mkdtemp(prefix=prefix, dir=root)
	with open(os.path.join(path, "run.pid"), "w", encoding="utf-8") as f:
		f.write(str(pid or os.getpid()))
	return path


def _kill_group(proc):
	"""Kill PROC and every process it started in its own session / group (best effort)."""
	if proc.returncode is None or not pc.is_windows():
		pc.kill_tree(proc)


def _ignore(directory, names):
	"""shutil.copytree ignore: cache folders, state, version control and benchmark results are not copied into a sandbox."""
	skip = {n for n in names if n in (".git", ".DS_Store", "__pycache__", ".state") or n.endswith(".pyc")}
	if os.path.basename(directory) == "benchmark" and "results" in names:
		skip.add("results")
	return skip


class Runner:
	"""Runs the parsed test files in sandboxes with a worker pool and a time limit per file."""

	def __init__(self, kit, jobs, timeout, out, tmp_root, verbose=False, folder=""):
		"""KIT = pristine kit checkout to copy; JOBS = workers; TIMEOUT = seconds per file; OUT = result folder or None."""
		self.verbose, self.folder = verbose, folder
		self.kit, self.jobs, self.timeout, self.out = kit, jobs, timeout, out
		self.root = run_folder(tmp_root)
		self.running = {}  # (file name, shard) -> Popen
		self.cancel = None
		self.lock = threading.Lock()
		self.stopping = False
		self.results = []  # (name, rc, seconds, output)

	def sandbox_env(self, work):
		"""Return the environment of one sandbox rooted at WORK (state, home, temp, fake claude, the variables test-kit.sh exports)."""
		env = tkit.clean_env(SESSION_MASTER_DASHBOARD_START_PORT=str(tkit.free_port()))
		env.pop("SMK_UNIT_SHARD", None)
		env.pop("SMK_TEST_MAX_LOAD", None)
		kit = os.path.join(work, "kit")
		bindir = os.path.join(work, "bin")
		for d in ("home", "tmp", "state", "bin"):
			os.makedirs(os.path.join(work, d), exist_ok=True)
		if os.name == "posix":
			with open(os.path.join(bindir, "claude"), "w") as f:
				f.write("#!/bin/sh\nexit 1\n")
			os.chmod(os.path.join(bindir, "claude"), 0o755)
		env.update({
			"SMK_TEST_SANDBOX": work,
			"HOME": os.path.join(work, "home"), "USERPROFILE": os.path.join(work, "home"),
			"TMPDIR": os.path.join(work, "tmp"), "TEMP": os.path.join(work, "tmp"), "TMP": os.path.join(work, "tmp"),
			"CLAUDE_PROJECT_DIR": kit, "CLAUDE_MASTER_DIR": os.path.join(work, "state"), "MASTER_NO_CAFFEINE": "1",
			"MASTER_QUESTIONS_FILE": os.path.join(work, "q.md"), "MASTER_TASKS_FILE": os.path.join(work, "t.md"),
			"SESSION_MASTER_KIT_LEDGER_OK": "1", "AFTER_DEMO_POLL": "0.5", "PATH": bindir + os.pathsep + env.get("PATH", ""),
		})
		env.setdefault("CLAUDE_SESSION_PID", str(os.getpid()))
		return env

	def run_one(self, name, flags, args, shard=None):
		"""Run one test file in a fresh sandbox; return (rc, seconds, output). The sandbox is deleted afterwards."""
		work = tempfile.mkdtemp("", "w", self.root)	# a neutral name: tests find their own processes by command-line text
		start = time.monotonic()
		try:
			kit = os.path.join(work, "kit")
			shutil.copytree(self.kit, kit, ignore=_ignore)
			os.makedirs(os.path.join(kit, ".claude"), exist_ok=True)
			os.makedirs(os.path.join(kit, "docs", "agent-status"), exist_ok=True)
			env = self.sandbox_env(work)
			if shard:
				env["SMK_UNIT_SHARD"] = shard
			py = sys.executable if os.name == "nt" else shutil.which("python3", path=env["PATH"]) or sys.executable
			cmd = [py] + flags + [os.path.join(HERE, "guard_signals.py"), os.path.join(kit, "tests", self.folder, name)]
			cmd += [kit if a == "$P" else a for a in args]
			logf = open(os.path.join(work, "out.txt"), "wb")
			try:
				proc = subprocess.Popen(cmd, cwd=kit, env=env, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
				                        **pc.group_kwargs())
				with self.lock:
					self.running[name, shard] = proc
				try:
					deadline = time.monotonic() + self.timeout
					while proc.poll() is None and time.monotonic() < deadline:
						if self.stopping or (self.cancel is not None and self.cancel.is_set()):
							_kill_group(proc)
							break
						try:
							proc.wait(timeout=min(0.1, max(0, deadline - time.monotonic())))
						except subprocess.TimeoutExpired:
							pass
					rc = proc.wait(timeout=max(0, deadline - time.monotonic()))
					note = ""
				except subprocess.TimeoutExpired:
					rc, note = 124, "\nTIMEOUT: killed after %d s\n" % self.timeout
				except BaseException:
					_kill_group(proc)
					proc.wait()
					raise
				_kill_group(proc)
				if self.stopping and rc != 0:
					note = note or "\nINTERRUPTED\n"
				proc.wait()
			finally:
				with self.lock:
					self.running.pop((name, shard), None)
				logf.close()
			with open(os.path.join(work, "out.txt"), "rb") as f:
				output = f.read().decode("utf-8", "replace") + note
			return rc, time.monotonic() - start, output
		finally:
			_rmtree(work)

	def finish(self, name, rc, secs, output):
		"""Record one result; with an output folder write NAME.out then NAME.rc (the reader waits for the .rc file)."""
		with self.lock:
			self.results.append((name, rc, secs, output))
		if self.out:
			with open(os.path.join(self.out, name + ".out"), "w", encoding="utf-8") as f:
				f.write(output)
			tmp = os.path.join(self.out, name + ".rc.tmp")
			with open(tmp, "w") as f:
				f.write(str(rc))
			os.replace(tmp, os.path.join(self.out, name + ".rc"))
		else:
			print("%s %s (%.2f s)" % ("PASS" if rc == 0 else "FAIL", name, secs), flush=True)
			if self.verbose or rc != 0:
				print("\n".join("  " + l for l in output.splitlines()), flush=True)
			if rc != 0 and os.environ.get("GITHUB_ACTIONS") == "true":
				print("\n".join(annotations(name, output)), flush=True)

	def run(self, jobs):
		"""Run JOBS (parallel ones with a worker pool, then the SOLO ones one at a time); return True when every file passed."""
		parallel = [j for j in jobs if j[0] not in SOLO]
		solo = [j for j in jobs if j[0] in SOLO]
		queue, pending = [], {}
		for name, flags, args in parallel:
			count = SHARDS.get(name, 1) if self.folder == "default" and self.jobs > 1 else 1
			queue.extend((name, flags, args, i, count) for i in range(count))
		queue.sort(key=lambda j: (-TIMINGS.get(j[0], 0) / j[4], SLOW_FIRST.index(j[0]) if j[0] in SLOW_FIRST else len(SLOW_FIRST)))
		qlock = threading.Lock()

		def worker():
			"""Take files from the queue until it is empty or the run is stopped."""
			while not self.stopping:
				with qlock:
					if not queue:
						return
					name, flags, args, i, count = queue.pop(0)
				tkit.wait_for_capacity(lambda: self.stopping)
				if self.stopping:
					return
				with qlock:
					start, parts = pending.setdefault(name, (time.monotonic(), {}))
				try:
					shard = "%d/%d" % (i, count) if count > 1 else None
					rc, secs, output = self.run_one(name, flags, args, shard)
				except Exception as exc:  # a sandbox that cannot be built fails that file only
					rc, secs, output = 1, 0.0, "runner error: %r\n" % (exc,)
				with qlock:
					parts[i] = (rc, output)
					if len(parts) != count:
						continue
					del pending[name]
				if count > 1:
					rc = next((parts[k][0] for k in range(count) if parts[k][0]), 0)
					output = "".join(parts[k][1] for k in range(count))
					secs = time.monotonic() - start
				self.finish(name, rc, secs, output)

		threads = [threading.Thread(target=worker) for _ in range(max(1, self.jobs))]
		try:
			for t in threads:
				t.start()
			for t in threads:
				while t.is_alive():
					t.join(0.5)
		except BaseException:
			self.stop()
			for t in threads:
				if t.ident is not None:
					t.join()
			raise
		for name, flags, args in solo:
			if self.stopping:
				break
			try:
				rc, secs, output = self.run_one(name, flags, args)
			except Exception as exc:
				rc, secs, output = 1, 0.0, "runner error: %r\n" % (exc,)
			self.finish(name, rc, secs, output)
		return all(r[1] == 0 for r in self.results) and len(self.results) == len(jobs)

	def stop(self):
		"""Kill every running test process group and stop taking new files."""
		self.stopping = True
		with self.lock:
			procs = list(self.running.values())
		for p in procs:
			_kill_group(p)

	def cleanup(self):
		"""Delete the sandbox root."""
		_rmtree(self.root)


def main(argv):
	"""Command line entry point; return the exit status."""
	ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
	ap.add_argument("--default-jobs", action="store_true", help="print the default worker count and exit")
	ap.add_argument("--run-folder", type=int, metavar="PID", help="create the temp folder of the test run with process id PID, print it and exit")
	ap.add_argument("--kit", default=os.path.dirname(HERE), help="kit checkout root (default: the folder above tests/)")
	ap.add_argument("--suite", help="use a custom shell fixture instead of tests/default")
	ap.add_argument("--jobs", type=int, default=None, help="workers (default: available CPUs, capped per device)")
	ap.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per file")
	ap.add_argument("--only", default="", help="comma-separated file names to run")
	ap.add_argument("--verbose", action="store_true", help="print all output and Windows exclusions")
	ap.add_argument("--windows", action="store_true", help="skip the files in NOT_PORTABLE")
	ap.add_argument("--out", default="", help="folder for NAME.out / NAME.rc result files")
	ap.add_argument("--tmpfs", action="store_true", help="use RAM-backed temporary storage when available")
	ap.add_argument("--list", action="store_true", help="print the files (with SOLO / NOT_PORTABLE marks) and exit")
	a = ap.parse_args(argv)
	if a.jobs is not None and a.jobs < 1:
		ap.error("--jobs must be positive")
	if a.default_jobs:
		print(default_jobs())
		return 0
	if a.run_folder:
		if a.tmpfs:
			ap.error("--run-folder inherits TMPDIR from its supervisor")
		print(run_folder(pid=a.run_folder))
		return 0
	if a.suite:
		with open(a.suite, encoding="utf-8") as f:
			jobs = parse_suite(f.read())
	else:
		jobs = discover(a.kit)
	if not jobs:
		ap.error("no tests discovered")
	if a.only:
		want = set(a.only.split(","))
		missing = want.difference(j[0] for j in jobs)
		if missing:
			ap.error("unknown test files: " + ", ".join(sorted(missing)))
		jobs = [j for j in jobs if j[0] in want]
	if a.windows:
		if a.verbose and not a.list:
			for name, _, _ in jobs:
				if name in NOT_PORTABLE:
					print("SKIP %s: %s" % (name, NOT_PORTABLE[name]), flush=True)
		jobs = [j for j in jobs if j[0] not in NOT_PORTABLE]
	if a.list:
		for name, flags, args in jobs:
			print(name, "SOLO: " + SOLO[name] if name in SOLO else "", "NOT PORTABLE: " + NOT_PORTABLE[name] if name in NOT_PORTABLE else "")
		return 0
	with tkit.test_temp_storage(a.tmpfs):
		return run_tests(a, jobs)


def run_tests(a, jobs):
	"""Keep ownership of the temporary storage until the test workers have stopped."""
	kit = os.path.abspath(a.kit)
	if a.out:
		os.makedirs(a.out, exist_ok=True)
	runner = Runner(kit, a.jobs or default_jobs(), a.timeout, a.out or None, os.environ.get("TMPDIR") or None, verbose=a.verbose, folder="" if a.suite else "default")
	interrupted = False

	def on_signal(signum, _frame):
		"""Let the workers stop and join before the supervisor releases storage."""
		nonlocal interrupted
		interrupted = True
		runner.stopping = True

	signal.signal(signal.SIGINT, on_signal)
	pc.on_stop_signals(on_signal)
	ok = False
	try:
		ok = runner.run(jobs)
	except KeyboardInterrupt:
		runner.stop()
		print("interrupted", file=sys.stderr)
		return 130
	finally:
		runner.stop()
		runner.cleanup()
		if a.out:
			open(os.path.join(a.out, "all.done"), "w").close()
	if interrupted:
		print("interrupted", file=sys.stderr)
		return 130
	if not a.out:
		bad = [r[0] for r in runner.results if r[1] != 0]
		print("%d files, %d FAIL%s" % (len(jobs), len(bad), ": " + " ".join(bad) if bad else ""))
	return 0 if ok else 1


if __name__ == "__main__":
	pc.on_stop_signals(lambda signum, frame: sys.exit(128 + signum))
	sys.exit(main(sys.argv[1:]))
