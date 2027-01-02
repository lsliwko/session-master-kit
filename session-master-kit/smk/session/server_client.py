"""Client of the SMK server: master.py write commands go to `POST /api/v3/run` of the project's one server, which runs them one
at a time. Server down: start it, wait up to 5 s, retry once with the same request id; still down, or the start failed: the
request waits for the next sweep or start. Also the shared files of client and server: key, record, results, start logs."""
import contextlib
import hmac
import json
import os
import re
import sys
import time

CHILD_ENV = "SMK_SERVER_CHILD"	# set in the commands the server runs: they write directly
REQUEST_ENV = "SMK_REQUEST_ID"	# the request id a server child stamps into its ledger events
OFF_ENV = "SESSION_MASTER_SERVER"	# "off": every command runs in this process (tests, recovery)
KEY_HEADER = "X-SMK-Key"
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
START_WAIT = 5.0	# seconds a client waits for a server it started (the hook budget too)
BUDGET = 5.0	# seconds of one client call with its retries
BACKOFF = (0.2, 0.5, 1.0)	# seconds between the tries of call()
QUEUED_EXIT = 75	# EX_TEMPFAIL: the write waits in the waiting folder
RESULT_DAYS = 1
_SECRET = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)", re.I)
_SECRET_OK = {"SESSION_MASTER_FENCE_TOKEN"}

# Built-in commands that write the ledger, the questions/tasks views or the inbox through the ledger: they run in the server.
WRITES = frozenset((
	"q-add", "q-picture", "q-edit", "q-answer", "q-asked", "q-done", "q-said", "q-handled", "q-reply", "q-reopen", "q-read", "q-write", "q-topic", "q-merge", "q-split", "q-similar",
	"q-note", "ledger-import", "t-reopen", "t-add", "t-done", "t-status", "t-amend", "t-pause", "t-resume", "t-dep-done", "t-block",
	"t-postrelease", "t-prerelease", "t-project", "t-set", "t-spend", "t-link", "t-topic", "archive"))
_DRY = ("--dry-run", "--check", "-h", "--help")


def key_path(state):
	"""The server key file of the state folder STATE."""
	return os.path.join(state, "server.key")


def record_path(state):
	"""The record of the running server (pid, port, server id)."""
	return os.path.join(state, "server.json")


def waiting_dir(state):
	"""Requests written while the server was down."""
	return os.path.join(state, "server-waiting")


def results_dir(state):
	"""Results of the requests the server ran (one file per request id, kept RESULT_DAYS)."""
	return os.path.join(state, "server-requests")


def start_log_dir(state):
	"""One log per start attempt (smk.session.server_start)."""
	return os.path.join(state, "server-start")


def ensure_key(state):
	"""Create the key file once (random, owner-only); return the key."""
	os.makedirs(state, exist_ok=True)	# the dashboard can be the first command of a project
	path = key_path(state)
	with _file_lock(path):	# one creator; a file left empty by a crash is written again
		key = _stored_key(state)
		if key:
			return key
		tmp = "%s.%d.tmp" % (path, os.getpid())
		with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="ascii") as f:
			key = os.urandom(32).hex()
			f.write(key + "\n")
		from smk.base import platform_compat as PC
		PC.replace_atomic(tmp, path)
	return key


@contextlib.contextmanager
def _file_lock(path):
	"""Cross-process lock of PATH (PATH.lock)."""
	from smk.session import locking
	with open(path + ".lock", "a") as f:
		locking.lock_ex(f)
		yield	# closing the file releases the lock


def _stored_key(state):
	"""The key, or None without one; OSError when the file is there and cannot be read."""
	try:
		with open(key_path(state), encoding="ascii") as f:
			return f.read().strip() or None
	except FileNotFoundError:
		return None


def read_key(state):
	"""The key, or None when the server never ran or the key cannot be read now."""
	try:
		return _stored_key(state)
	except OSError:
		return None


def key_ok(state, given):
	"""Constant-time check of the key a request sent."""
	key = read_key(state)
	return bool(key and given) and hmac.compare_digest(key.encode(), str(given).encode())


def _write(path, text):
	"""Atomic write of TEXT to PATH (folders made as needed)."""
	from smk.base import platform_compat
	platform_compat.state_files().write_file(path, text)	# its temp name is one that the maintenance removes


def write_record(state, rec):
	"""Publish the record of the running server."""
	os.makedirs(state, exist_ok=True)
	with _file_lock(record_path(state)):
		_write(record_path(state), json.dumps(rec) + "\n")


def read_record(state):
	"""The record of the server, or None."""
	try:
		with open(record_path(state), encoding="utf-8") as f:
			rec = json.load(f)
		return rec if isinstance(rec, dict) and isinstance(rec.get("port"), int) else None
	except (OSError, ValueError):
		return None


def clear_record(state, server_id):
	"""Remove the record when it names SERVER_ID."""
	from smk.base import platform_compat as PC
	try:
		with _file_lock(record_path(state)):	# no successor is published between the read and the removal
			rec = read_record(state)
			if rec and rec.get("server_id") == server_id:
				os.remove(record_path(state))
	except (OSError, PC.state_files().LockTimeout):
		pass


def read_result(state, rid):
	"""The stored result of request RID, or None."""
	try:
		with open(os.path.join(results_dir(state), rid + ".json"), encoding="utf-8") as f:
			res = json.load(f)
		return res if isinstance(res, dict) else None
	except (OSError, ValueError):
		return None


def write_result(state, rid, res):
	"""Store the result of request RID; results older than RESULT_DAYS are removed on the way."""
	folder = results_dir(state)
	_write(os.path.join(folder, rid + ".json"), json.dumps(res) + "\n")
	limit = time.time() - RESULT_DAYS * 86400
	try:
		for entry in os.scandir(folder):
			if entry.name.endswith(".json") and entry.stat().st_mtime < limit:
				os.remove(entry.path)
	except OSError:
		pass


def last_failed_start(state):
	"""Name, time and first line of the newest failed start log after which no start succeeded, or None."""
	try:
		logs = sorted(e for e in os.listdir(start_log_dir(state)) if e.endswith(".log"))
	except OSError:
		return None
	for name in reversed(logs):
		try:
			with open(os.path.join(start_log_dir(state), name), encoding="utf-8", errors="replace") as f:
				head = f.readline().strip()
		except OSError:
			continue
		if head.startswith("RESULT ok"):
			return None
		if head.startswith("RESULT failed"):
			return {"log": os.path.join(start_log_dir(state), name), "line": head}
	return None


def enabled(cmd, args, plugin_writes=False):
	"""True when this master.py command goes to the server."""
	if os.environ.get(CHILD_ENV) == "1" or os.environ.get(OFF_ENV, "").lower() in ("off", "0", "no"):
		return False
	if not (cmd in WRITES or plugin_writes):
		return False
	from smk.base import suspension
	from smk.session import home
	if suspension.active() or any(a in _DRY for a in args):
		return False
	if not suspension.dashboard(home.KIT_STATE):
		return True
	# During a manual stop, use the local writer's locked read and share its restore with the command.
	from smk.base.flat import submod
	from smk.ledger import access
	try:
		ledger = access.current(submod)
		ledger._with_ledger_lock(ledger.ledger_events)
	except Exception:
		return True	# let startup diagnostics and the waiting queue handle a failed check
	return False


def _client_env(home):
	"""The caller's environment with its session identity resolved here (the server's children have no session ancestor);
	names that look like secrets are left out."""
	from smk.session import processes
	env = {k: v for k, v in os.environ.items() if k in _SECRET_OK or not _SECRET.search(k)}
	pid, provider = processes.session_pid_and_provider()	# one walk up the ancestors for both
	env = home.P.child_env(home.PROJECT, home.STATE, pid=pid, base=env) if pid else home.P.child_env(home.PROJECT, home.STATE, base=env)
	if os.environ.get("SESSION_MASTER_PROVIDER"):
		provider = processes.session_provider()	# a named one wins
	if provider and not env.get("SESSION_MASTER_PROVIDER"):
		env["SESSION_MASTER_PROVIDER"] = provider
	return {k: v for k, v in env.items() if k in _SECRET_OK or not _SECRET.search(k)}


def call(state, method, path, payload=None, timeout=5.0, attempts=3):
	"""One API v3 call to the server of STATE: (status, json) or None when no server answers. Connection errors, timeouts and
	5xx answers are tried again (ATTEMPTS in all, BACKOFF between them) with the same payload, so the same request id; 4xx never.
	A timeout longer than BUDGET (a long command) is not tried again: the server keeps running it."""
	r = None
	deadline = time.monotonic() + BUDGET
	retry_after = []
	for attempt in range(max(1, attempts)):
		if attempt:
			delay = BACKOFF[min(attempt - 1, len(BACKOFF) - 1)]
			if retry_after:
				delay = max(delay, retry_after.pop())
				if time.monotonic() + delay > deadline:
					break
			time.sleep(delay)
		r, timed_out = _call_once(state, method, path, payload, timeout, retry_after=retry_after)
		if r is not None and r[0] < 500 or timed_out and timeout > BUDGET:
			return r
	return r


def republish(state, port):
	"""Ask the server on PORT, which the record of STATE may not name, to publish its record and hook config again; answer as call()."""
	return _call_once(state, "POST", "/api/v3/record", {}, BUDGET, port)[0]


def _call_once(state, method, path, payload, timeout, port=None, retry_after=None):
	"""(answer or None, True when it timed out) of one try of call()."""
	rec, key = {"port": port} if port else read_record(state), read_key(state)
	if not rec or not key:
		return None, False
	data = None if payload is None else json.dumps(payload).encode("utf-8")
	import urllib.error	# here: no other command pays for the network modules
	import urllib.request
	req = urllib.request.Request("http://127.0.0.1:%d%s" % (rec["port"], path), data=data, method=method,
	                             headers={KEY_HEADER: key, "Content-Type": "application/json"})
	opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
	try:
		with opener.open(req, timeout=timeout) as r:
			return (r.status, json.loads(r.read().decode("utf-8"))), False
	except urllib.error.HTTPError as ex:
		if ex.code == 503 and retry_after is not None:
			delay = (ex.headers or {}).get("Retry-After", "").strip()
			if delay.isascii() and delay.isdigit():
				retry_after.append(int(delay[:9]))
		try:
			return (ex.code, json.loads(ex.read().decode("utf-8"))), False
		except ValueError:
			return (ex.code, {"ok": False, "error": str(ex)}), False
	except TimeoutError:
		return None, True
	except urllib.error.URLError as ex:
		return None, isinstance(ex.reason, TimeoutError)
	except (OSError, ValueError):
		return None, False


def ping(state, project, timeout=2.0, attempts=1):
	"""The ping answer of this project's server, or None (one try by default: callers poll it)."""
	r = call(state, "GET", "/api/v3/ping", timeout=timeout, attempts=attempts)
	if r and r[0] == 200 and r[1].get("project") == project:
		return r[1]
	return None


def start_server(home, reason, wait=True):
	"""Start the server through `kit_cli.py server --start` (it writes the start log); (ok, one line). WAIT false: start it in the
	background and return at once (hooks poll ping within their budget)."""
	from smk.base import suspension
	if suspension.active() or not wait and suspension.dashboard(home.KIT_STATE):
		return False, suspension.ERROR if suspension.active() else "dashboard stopped on purpose"
	import subprocess
	from smk.base import platform_compat as PC
	cli = os.path.join(home.KIT_DIR, "kit_cli.py")
	if not wait:
		try:
			subprocess.Popen([sys.executable, "-I", cli, "server", "--start", "--quiet", "--reason", reason, "--dir", home.PROJECT],
			                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=home.P.service_env(), **PC.detach_kwargs_visible())
		except OSError as ex:
			return False, "SMK server did not start: %s" % ex
		return True, "SMK server start begun"
	try:
		r = subprocess.run([sys.executable, "-I", cli, "server", "--start", "--quiet", "--reason", reason, "--dir", home.PROJECT],
		                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, env=home.P.service_env())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, "SMK server did not start: %s" % ex
	lines = (r.stdout.strip() or r.stderr.strip()).splitlines()
	return r.returncode == 0, lines[-1] if lines else ""


def queue(state, req):
	"""Write REQ into the waiting folder; return its path."""
	path = os.path.join(waiting_dir(state), "%s.%09d-%s.json" % (time.strftime("%Y%m%d-%H%M%S"), time.time_ns() % 10**9, req["id"]))
	_write(path, json.dumps(req) + "\n")
	return path


def forward(home, argv):
	"""Run master.py ARGV in the server; print its output and return its exit code (QUEUED_EXIT when it waits)."""
	req = {"id": os.urandom(16).hex(), "argv": list(argv), "cwd": os.getcwd(), "env": _client_env(home), "sent": time.time()}
	state = home.STATE
	timeout = 600.0
	for attempt in range(2):
		from smk.base import suspension
		if suspension.active():
			sys.stderr.write("Check request %s before retrying. Emergency stop in progress.\n" % req["id"])
			return 1
		if attempt or ping(state, home.PROJECT) is None:
			ok, line = start_server(home, "client " + argv[0])
			if not ok and ping(state, home.PROJECT) is None:	# the start has already waited for a start by another process
				break
			deadline = time.monotonic() + START_WAIT
			while ping(state, home.PROJECT, timeout=0.5) is None and time.monotonic() < deadline:
				time.sleep(0.1)
		r = call(state, "POST", "/api/v3/run", req, timeout=timeout)
		if r is not None and r[0] == 200 and isinstance(r[1], dict):
			sys.stdout.write(r[1].get("out", ""))
			sys.stderr.write(r[1].get("err", ""))
			sys.stdout.flush()
			return int(r[1].get("rc") or 0)
		if r is not None and r[0] == 503:
			break	# busy after retries: queue this same id, without a second start
		if r is not None and r[0] != 200:
			sys.stderr.write("SMK server refused the command: %s\n" % (r[1].get("error") if isinstance(r[1], dict) else r[0]))
			return 2
	if suspension.active():
		sys.stderr.write("Check request %s before retrying. No replay queued.\n" % req["id"])
		return 1
	path = queue(state, req)
	failed = last_failed_start(state)
	sys.stderr.write("QUEUED: the SMK server is busy or unavailable; the write waits in %s for the next sweep or start. Start log: %s\n"
	                 % (path, failed["log"] if failed else start_log_dir(state)))
	return QUEUED_EXIT
