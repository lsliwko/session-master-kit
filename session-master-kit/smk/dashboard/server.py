"""HTTP server, port choice, the request handler and the command line entry point."""
import contextlib
import gc
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from smk.upkeep import ignored_values
from smk.base.errors import KitError
from smk.upkeep import facts
from smk.upkeep import perf
from smk.session import identity
from smk.dashboard import actions_questions
from smk.dashboard import embedding_queue
from smk.dashboard import metrics_sqlite
from smk.dashboard import ownership
from smk.dashboard import render
from smk.dashboard import restart
from smk.dashboard import server_v3
from smk.dashboard import settings
from smk.dashboard import shared
from smk.dashboard import snapshot
from smk.dashboard import snapshot_cache
from smk.dashboard import snapshot_live
from smk.dashboard import snapshot_parts
from smk.session import home
from smk.session import script_runs


DEFAULT_PORT = 8765
PORT_SEARCH_COUNT = 100
MAX_WORKERS = 27	# 16 places for ordinary requests and the 11 reserved ones of _DashboardServer
SOCKET_TIMEOUT = 10
_BUSY = (b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 1\r\n"
         b"Connection: close\r\nContent-Length: 0\r\n\r\n")


def _busy(request):
	"""Send a complete response even when there is no worker to parse the headers."""
	with contextlib.suppress(OSError):
		request.settimeout(0.1)
		request.sendall(_BUSY)
		request.shutdown(socket.SHUT_WR)


class _DashboardServer(ThreadingHTTPServer):
	"""ThreadingHTTPServer whose port bind is exclusive on every platform (Windows would otherwise let two servers share a port)."""
	allow_reuse_address = not shared.PC.is_windows()
	request_queue_size = 128	# waiting connections (default 5): hooks of several sessions connect at the same time

	def __init__(self, address, handler):
		"""Track requests independently of the daemon threads so restart can drain them with a deadline."""
		self._active = {}
		self._reserved = {"hook": 7, "identity": 1, "page": 2, "command": 1}
		self._slots = {}
		self._request_done = threading.Condition()
		self.ready = None
		super().__init__(address, handler)

	def server_bind(self):
		"""Bind exclusively (see platform_compat.exclusive_bind)."""
		shared.PC.exclusive_bind(self.socket)
		super().server_bind()

	def process_request(self, request, address):
		"""Register an accepted request before starting its worker."""
		with self._request_done:
			full = len(self._active) >= MAX_WORKERS
			if not full:
				request.settimeout(SOCKET_TIMEOUT)
				self._active[request] = time.monotonic() + 2 * SOCKET_TIMEOUT
		if full:
			_busy(request)
			request.close()
			return
		try:
			super().process_request(request, address)
		except BaseException:
			self._finished(request)
			raise

	def process_request_thread(self, request, address):
		"""Release the request from the restart drain after the response or disconnect."""
		try:
			super().process_request_thread(request, address)
		finally:
			self._finished(request)

	def admit(self, request, method, path):
		"""After header parsing, use the route's reserved place first, then the shared pool."""
		route = path.partition("?")[0]
		group = None
		if method == "POST" and route == "/api/v3/hook":
			group = "hook"
		elif method == "POST" and route == "/api/v3/run":
			group = "command"
		elif route in ("/api/server-id", "/api/v2/meta", "/api/v3/ping", "/api/v3/record",
		               "/api/v2/server/shutdown", "/api/v2/server/restart"):
			group = "identity"
		elif method == "GET" and (route in ("/", "/index.html", "/v2") or route.startswith(("/v2/", "/favicon."))):
			group = "page"
		with self._request_done:
			if group and self._reserved[group]:
				self._reserved[group] -= 1
				self._slots[request] = group
			elif len(self._slots) + sum(self._reserved.values()) < MAX_WORKERS:
				self._slots[request] = None
			else:
				return False
			return True

	def _finished(self, request):
		"""Wake a draining listener when a worker finishes."""
		with self._request_done:
			group = self._slots.pop(request, None)
			if group:
				self._reserved[group] += 1
			self._active.pop(request, None)
			self._request_done.notify_all()

	def drain(self, timeout=5):
		"""Give requests time to finish once the listener is closed, then release any remaining connections."""
		with self._request_done:
			self._request_done.wait_for(lambda: not self._active, timeout=timeout)
			for request in self._active:
				try:
					request.shutdown(socket.SHUT_RDWR)
				except OSError:
					pass
				request.close()

	def service_actions(self):
		"""Signal readiness once the replacement has entered the request loop."""
		# A stream of short reads can keep resetting the idle timeout. Each connection
		# carries one request. Closing the read half leaves long responses writable.
		now = time.monotonic()
		with self._request_done:
			for request, deadline in self._active.items():
				if deadline is not None and now >= deadline:
					self._active[request] = None
					with contextlib.suppress(OSError):
						request.shutdown(socket.SHUT_RD)
		if callable(self.ready):
			self.ready()
			self.ready = None
		elif self.ready:
			path, version = self.ready
			shared.PC.state_files().write_file(path, version, fsync=False)
			self.ready = None


def _start_port():
	"""First port of the search: $SESSION_MASTER_DASHBOARD_START_PORT (tests), else 8765."""
	try:
		return int(os.environ.get("SESSION_MASTER_DASHBOARD_START_PORT") or DEFAULT_PORT)
	except ValueError:
		return DEFAULT_PORT


def _last_port(path):
	"""Read the last bound port, ignoring missing, damaged and out-of-range values."""
	try:
		with open(path, "rb") as f:
			raw = f.read(17)
		if len(raw) <= 16 and raw.strip().isdigit():
			port = int(raw)
			if 1 <= port <= 65535:
				return port
	except OSError:
		pass
	return None


def _port_holder(port):
	"""Text " (held by the dashboard of project NAME)" when the answer on 127.0.0.1:PORT tells the project of a dashboard, else "". Waits at most 1 second."""
	import urllib.request
	try:
		opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
		with opener.open(f"http://127.0.0.1:{port}/api/v2/meta", timeout=1) as r:
			name = json.loads(r.read(65536).decode("utf-8"))["data"]["project"]
		return f" (held by the dashboard of project {name})" if isinstance(name, str) and name else ""
	except (OSError, ValueError, KeyError, TypeError, RecursionError):
		return ""


def _bind_server(handler, port, remembered=None, restoring=False):
	"""Return a bound server. PORT None: try REMEMBERED, then search from the start port (at most 100 search candidates). A given PORT is
	retried for $SESSION_MASTER_DASHBOARD_BIND_WAIT seconds (default 3, the old process of a restart may still hold it), then the
	function raises KitError with status 1. RESTORING retries the previously bound port longer."""
	if port is None:
		first = _start_port()
		candidates = [remembered] if remembered is not None else []
		candidates.extend(p for p in range(first, first + PORT_SEARCH_COUNT) if p != remembered)
		for candidate in candidates:
			try:
				return _DashboardServer(("127.0.0.1", candidate), handler)
			except OSError:
				continue
		raise KitError(f"dashboard: no free port from {first} to {first + PORT_SEARCH_COUNT - 1}")
	try:
		wait = float(os.environ.get("SESSION_MASTER_DASHBOARD_BIND_WAIT") or 3)
	except ValueError:
		wait = 3.0
	deadline = time.monotonic() + (max(wait, 30.0) if restoring else wait)	# a restore ends too: it holds the transition lock
	while True:
		try:
			return _DashboardServer(("127.0.0.1", port), handler)
		except OSError as ex:
			if time.monotonic() >= deadline:
				raise KitError(f"dashboard: port {port} is already in use or cannot be bound ({ex}){_port_holder(port)}; give another --port or none to take the next free one")
			time.sleep(0.2)


def running_dashboard():
	"""Return (port, pid) of a dashboard of this project that still runs (pid file, live pid that is dashboard.py, serves this project), else None."""
	return ownership.find(home.KIT_DIR, shared.M.PROJECT)


def serve(port=None, args=()):
	"""Run the dashboard HTTP server until shut down or restarted; PORT None tries the last port before searching from 8765.

	Serves the page at `/v2/dashboard` (`/` and `/v2` redirect there) and the REST API `/api/v2`, plus `/api/server-id` and the favicon; requests with a foreign Host header are refused.
	"""
	server_id = os.urandom(16).hex()
	restarting = threading.Event()
	shutting_down = threading.Event()
	write_lock = threading.Lock()
	command = [sys.executable, "-I", os.path.join(shared.KIT_DIR, "dashboard.py")]
	ready_file = shared.PC.replacement_ready_file()
	if ready_file and shared.M.install_pending():
		raise KitError("dashboard: installation resumed before the replacement could start")
	version_stamp, kit_version = snapshot_cache._file_sig(*shared.M.VERSION_PATHS), shared.M.kit_version()
	api_v2 = shared._load("dashboard_api_v2")	# the page + /api/v2 REST API (DASHBOARD-API.md)
	api_v2.bind(globals())
	if "--startup-check" in args:
		# Resolve the lazy modules used by the listener and panels without reading the underlying data.
		if not callable(shared.ledger.q_field) or not callable(shared.reporting.jsonl):
			raise KitError("dashboard: missing ledger or reporting support")
		if "--report" in args:	# the start log of kit_cli.py server: folders and the ledger check, one JSON line
			print(json.dumps(server_v3.startup_report()), flush=True)
		return
	from smk.base import suspension
	suspension.require_start()
	v2_ctx = {"server_id": server_id, "kit_version": kit_version, "version_stamp": version_stamp, "command": command, "write_lock": write_lock,
	          "restarting": restarting, "shutting_down": shutting_down}

	class Handler(BaseHTTPRequestHandler):
		"""Request handler of the dashboard: the page, the REST API and the favicon."""

		def parse_request(self):
			"""Limit work by route without blocking the listener on an incomplete request."""
			if not super().parse_request():
				return False
			if (not suspension.active() or self.path in ("/api/server-id", "/api/v2/meta")) and self.server.admit(self.request, self.command, self.path):
				return True
			self.close_connection = True
			_busy(self.request)
			return False

		def log_message(self, fmt, *args):
			"""Silence the per-request access log."""
			pass

		def _send_json(self, code, payload):
			"""Send PAYLOAD as compact JSON with the status CODE."""
			body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
			self.send_response(code)
			self.send_header("Content-Type", "application/json; charset=utf-8")
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def _host_ok(self):
			# F2: refuse DNS-rebinding Host headers
			"""Return True when the Host header names this server; otherwise answer 403 (DNS-rebinding guard)."""
			port_ = self.server.server_port
			if self.headers.get("Host") in (f"127.0.0.1:{port_}", f"localhost:{port_}"):
				return True
			self._send_json(403, {"ok": False, "error": "unexpected Host header"})
			return False

		def do_GET(self):
			"""Answer GET requests: the v2 page and API, the server id and the favicon."""
			if not self._host_ok():
				return
			if server_v3.owns(self.path):
				server_v3.handle(self, "GET")
				return
			if api_v2.owns(self.path):
				if str(self.headers.get("User-Agent")).startswith("Mozilla"):	# a browser, not a probe of the kit
					embedding_queue.page_seen()
				api_v2.handle(self, "GET", v2_ctx)
				return
			if self.path == "/metrics":
				from smk.dashboard import queue_api
				text = queue_api.page()
				if text is not None:
					body = text.encode("utf-8")
					self.send_response(200)
					self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
					self.send_header("Content-Length", str(len(body)))
					self.end_headers()
					self.wfile.write(body)
					return
			if self.path == "/api/server-id":
				self._send_json(200, {"server_id": server_id})
				return
			if self.path in ("/favicon.ico", "/favicon.png", "/favicon.svg"):
				body, mime, _uri = render._load_favicon()
				self.send_response(200)
				self.send_header("Content-Type", mime)
				self.send_header("Cache-Control", "public, max-age=86400")
				self.send_header("Content-Length", str(len(body)))
				self.end_headers()
				self.wfile.write(body)
				return
			self._send_json(404, {"ok": False, "error": "not found"})

		def _v2_write(self, method):
			"""PUT, PATCH and DELETE exist only in API v2 (dashboard_api_v2 answers 404 for any other path)."""
			if self._host_ok():
				api_v2.handle(self, method, v2_ctx)

		def do_PUT(self):
			"""API v2 PUT."""
			self._v2_write("PUT")

		def do_PATCH(self):
			"""API v2 PATCH."""
			self._v2_write("PATCH")

		def do_DELETE(self):
			"""API v2 DELETE."""
			self._v2_write("DELETE")

		def do_POST(self):
			"""API v2 POST."""
			if not self._host_ok():
				return
			if server_v3.owns(self.path):
				server_v3.handle(self, "POST")
				return
			if api_v2.owns(self.path):
				api_v2.handle(self, "POST", v2_ctx)
				return
			self._send_json(404, {"ok": False, "error": "not found"})

	port_path = os.path.join(shared.M.STATE, "dashboard-port")
	attempted = set()
	state = home.KIT_STATE
	args = list(args)
	generation = None
	if "--generation" in args:
		i = args.index("--generation")
		if not ready_file or i + 1 >= len(args):
			raise KitError("dashboard: missing launch reservation")
		generation = args[i + 1]
		del args[i:i + 2]
		if os.path.basename(os.path.dirname(os.path.dirname(ready_file))) == ".state":	# the parent, of a kit before 15.1.0, publishes there
			state = ownership.folders(home.KIT_DIR)[1]

	def loop_pid():
		"""The pid in the record of the task loop, or None."""
		try:
			with open(os.path.join(shared.M.STATE, "plugins", "task_progress", "task-loop.pid.json"), encoding="utf-8") as f:
				return json.load(f).get("pid")
		except (OSError, ValueError, AttributeError):
			return None

	from smk.dashboard import api_views	# late: the panel ids, after the server's own modules are set up
	on, limit = perf.settings(shared.M.CONFIG)
	perf.LOG = perf.Log(shared.M.STATE, kit_version, on, limit, post=lambda text: shared.M.post("speed-watch", text, quiet=True),
	                    loop=loop_pid, names=api_views._PANEL_BY_ID)

	def remember():
		"""Publish the port only after the generation is accepted."""
		try:
			shared.PC.state_files().write_file(port_path, str(port) + "\n")
		except OSError:
			pass

	def ready():
		"""Report from the request loop. Only the parent publishes ownership during a handoff; a record in KIT_DIR/.state moves then."""
		nonlocal state, pidfile
		if not os.path.isdir(os.path.dirname(ready_file)):
			raise KitError("dashboard: launch expired")
		shared.PC.state_files().write_file(ready_file, json.dumps(rec), fsync=False)
		with ownership.transition(home.KIT_DIR):
			if ownership.read(pidfile) != rec:
				raise KitError("dashboard: launch superseded")
			if state != home.KIT_STATE:
				old, state = pidfile, home.KIT_STATE
				pidfile = ownership.marker(state, port)
				ownership.publish(pidfile, rec)
				ownership.clear(old, rec)
			remember()

	restoring = False
	while True:
		child = generation and not restoring
		# A launched child's parent holds the lock until service_actions sends its receipt.
		with contextlib.nullcontext() if child else ownership.transition(home.KIT_DIR):
			ownership.admit(home.KIT_STATE, ready_file or restoring or "--automatic" in args)
			if restoring and ownership.read(pidfile) != rec:
				return
			if not child and port is None and ownership.find(home.KIT_DIR, shared.M.PROJECT, starting=True):
				return
			srv = _bind_server(Handler, port, _last_port(port_path) if port is None else None, restoring=restoring)
			port = srv.server_port
			pidfile = ownership.marker(state, port)
			try:
				if not restoring:
					rec = identity.process_identity(os.getpid(), "dashboard", shared.M.PROJECT)
					rec.update(generation=generation or os.urandom(16).hex(), detached=bool(generation),
					           version=kit_version, server_id=server_id, port=port)
					owner = identity.env_owner()	# the master that started this service; a self-restart passes it on
					if owner:
						rec["owner"] = owner
				if child:
					srv.ready = ready
				else:
					old = ownership.read(pidfile)
					if old != rec and ownership.state_of(old, port, shared.M.PROJECT, command[2]) != "dead":
						raise KitError("dashboard: previous ownership unconfirmed")
					ownership.publish(pidfile, rec)
					remember()
					if ready_file and not restoring:
						srv.ready = (ready_file, kit_version)  # handoff from an older parent
			except BaseException:
				srv.server_close()
				raise
		srv.handle_error = lambda request, client_address: restart._handle_server_error(srv, request, client_address)
		def stop_on_marker():
			"""Close admission immediately, then let already admitted writers finish."""
			shutting_down.set()
			srv.shutdown()
		server_v3.started(port, server_id)
		facts.note(shared.M.STATE, facts.RESTARTS, {"what": "server", "pid": os.getpid(), "port": port, "kit": kit_version})
		try:
			print(f"session-master dashboard listening on http://127.0.0.1:{port}{api_v2.PAGE_PATH}  (REST API: /api/v2; Ctrl-C to stop)", flush=True)
			ignored_values.show(shared.M.CONFIG, shared.M.STATE)
			def background():
				"""A staged server answers ownership probes only until commit."""
				if not suspension.ready():
					stop_on_marker()
					return
				if shared.M.CONFIG.get("dashboard_auto_restart", True) and os.environ.get("SESSION_MASTER_DASHBOARD_AUTO_RESTART") != "0":
					threading.Thread(target=restart._watch_kit_files, args=(srv, v2_ctx, attempted), daemon=True).start()
				threading.Thread(target=lambda: script_runs.watch(shutting_down), daemon=True).start()
				perf.LOG.start()
				actions_questions._AHEAD["on"] = True
				if shared.PQ is not None and hasattr(shared.PQ, "BACKGROUND"):
					shared.PQ.BACKGROUND[0] = True
				with embedding_queue.running():
					finished.wait()
			finished = threading.Event()
			helper = threading.Thread(target=background, daemon=True)
			helper.start()
			try:
				with suspension.watch(stop_on_marker):
					srv.serve_forever()
			finally:
				finished.set()
				helper.join(2)
		except KeyboardInterrupt:
			shutting_down.set()
		finally:
			srv.server_close()
			srv.drain(60 if suspension.active() else 5)
			perf.LOG.stop()
			server_v3.stopped(server_id)
			if not restarting.is_set() or shutting_down.is_set():
				with ownership.transition(home.KIT_DIR):
					ownership.clear(pidfile, rec)
		if suspension.active() or not restarting.is_set() or shutting_down.is_set():
			return
		argv = command + args
		if "--port" in args:
			argv[len(command) + args.index("--port") + 1] = str(port)
		else:
			argv += ["--port", str(port)]
		with ownership.transition(home.KIT_DIR):
			if ownership.read(pidfile) != rec or rec.get("stopping"):
				return
			automatic = "restart_version" in v2_ctx
			version = v2_ctx.pop("restart_version", None)
			if shared.M.install_pending() or (automatic and snapshot_cache._file_sig(*shared.M.VERSION_PATHS) != v2_ctx["version_stamp"]):
				attempted.discard(version)
			else:
				print("dashboard: restarting on port %s%s" % (port, " for kit " + version if version else ""), file=sys.stderr, flush=True)
				try:
					ownership.launch(argv, state, shared.M.PROJECT, port, version, previous=rec, env=shared.P.service_env())
					return
				except OSError:
					restart._restart_error(v2_ctx, version or "changed kit files", "replacement unavailable")
			restarting.clear()
			restoring = True


USAGE = 'Zero-dependency local usage & orchestration dashboard for session-master-kit.\n\nUsage:\n  python3 -I session-master-kit/dashboard.py [--port N]             # run live HTTP dashboard (auto-refresh 5.00 s)\n  python3 -I session-master-kit/dashboard.py --json                 # print live JSON snapshot to stdout\n  python3 -I session-master-kit/dashboard.py --self-test            # provider self-test: one line per provider in use, exit 1 on a gap\n'


def _check_project(port):
	"""Verify that this exact installation is selectable on a loopback dashboard, without starting a server."""
	import http.client
	key = "machine:" + shared.P.project_id(shared.M.PROJECT)
	conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
	try:
		conn.request("GET", "/api/v2/meta")
		response = conn.getresponse()
		meta = json.loads(response.read(1024 * 1024))["data"]
		projects = meta.get("machine_projects")
		if response.status == 200 and isinstance(projects, dict) and key in projects:
			print(f"{projects[key]} is selectable on port {port} ({key}).")
			return 0
		print(f"Project {key} is not registered on port {port}. Check the dashboard version and state root, then run install or claim.")
	except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
		print(f"Cannot read dashboard metadata on port {port}.")
	finally:
		conn.close()
	return 1


def main(argv=None):
	"""Print a snapshot, run a check or serve the dashboard on the selected port."""
	a = list(sys.argv[1:] if argv is None else argv)
	if "--help" in a or "-h" in a:
		print("Session Master Kit " + shared.M.kit_version())
		print(USAGE.strip())
		print("  python3 -I session-master-kit/dashboard.py --check --port N     # verify this project's registration")
		return 0
	if "--check" in a:
		if "--port" not in a or a.index("--port") + 1 >= len(a):
			raise KitError("dashboard --check requires --port N")
		value = a[a.index("--port") + 1]
		if not value.isdecimal() or not 1 <= int(value) <= 65535:
			raise KitError("dashboard --check needs a port between 1 and 65535")
		return _check_project(int(value))
	if "--self-test" in a:
		result = snapshot_parts._provider_self_test(settings._read_general_settings(), shared.reporting.jsonl(os.path.join(shared.M.STATE, "session-stats.jsonl")), force=True)
		if result.get("error"):
			print("self-test failed: " + result["error"])
			return 2
		for line in shared.PST.lines(result):
			print(line)
		return 1 if any(p["status"] == "GAP" for p in result["providers"]) else 0
	if "--startup-check" in a:
		serve(args=a)
		return 0
	if "--json" in a or "--once" in a:	# --once: the startup check a server of kit 10.10.0 or older runs on this file before it restarts
		found = snapshot.collect_snapshot()
		print(json.dumps({k: v for k, v in found.items() if not k.startswith("_")}))	# "_..." keys are for the server, some hold bytes
		return 0
	port = None
	if "--port" in a:
		i = a.index("--port")
		port = int(a[i + 1])
	elif "--generation" not in a:
		running = running_dashboard() or ownership.find_shared(shared.M.PROJECT, shared.P)
		if running:
			print(f"dashboard already running (pid {running[1]}): http://127.0.0.1:{running[0]}/v2/dashboard")
			return 0
	gc.set_threshold(50000, *gc.get_threshold()[1:])	# a collection builds many short-lived records: collect young objects less often
	snapshot_parts._FAST_COPIES_STATE["async"] = True
	metrics_sqlite._DISCOVER_ASYNC = True
	try:
		serve(port, a)
	except OSError as ex:
		raise KitError("dashboard: " + str(ex)) from ex
	return 0


