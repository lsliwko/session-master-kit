"""Dashboard REST API v2: the route table, request dispatch and page serving."""
import contextlib
import html
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.parse

from smk.dashboard import api_actions
from smk.dashboard import api_core
from smk.dashboard import api_reads
from smk.dashboard import api_views
from smk.dashboard import machine
from smk.dashboard import shared
from smk.dashboard import snapshot_live


_INDEX_LOCK = threading.Lock()
_INDEX_WORKERS = threading.BoundedSemaphore(4)
_INDEX_BYTES = 8 * 1024 * 1024


@contextlib.contextmanager
def _index_write():
	"""Serialize index updates without queuing callers or holding the dashboard write lock."""
	if not _INDEX_LOCK.acquire(blocking=False):
		raise api_core.ApiError(409, "busy", "An index update or consolidation check is already running.")
	try:
		yield
	finally:
		_INDEX_LOCK.release()


def _index_call(kind, op, **options):
	"""Run one isolated search command against the dashboard project and state folder."""
	env = shared.P.child_env(shared.M.PROJECT, shared.M.STATE)
	env["SESSION_MASTER_SEARCH_VIA"] = "http"
	if not _INDEX_WORKERS.acquire(blocking=False):
		raise api_core.ApiError(503, "unavailable", "index workers busy")
	try:
		with tempfile.TemporaryFile() as output:
			subprocess.run([sys.executable, "-I", "-X", "utf8", os.path.join(shared.KIT_DIR, "dashboard_index.py"), kind, op],
			               input=json.dumps(options).encode(), stdout=output, stderr=subprocess.DEVNULL, cwd=shared.M.PROJECT,
			               env=env, timeout=240 if op == "update" else 35, check=True)
			output.seek(0)
			raw = output.read(_INDEX_BYTES + 1)
			if len(raw) > _INDEX_BYTES:
				raise api_core.ApiError(503, "unavailable", "index result too large")
			data = json.loads(raw)
	except subprocess.TimeoutExpired:
		raise api_core.ApiError(503, "unavailable", kind + " index command timed out")
	except (OSError, subprocess.SubprocessError, ValueError):
		raise api_core.ApiError(503, "unavailable", kind + " index command failed; check the search tools and index")
	finally:
		_INDEX_WORKERS.release()
	if "error" in data:
		raise api_core.ApiError(*data["error"])
	return data


def get_index(_ctx, query, kind):
	"""Check HTTP query parameters and pass search options to the index worker."""
	if any(len(values) != 1 for values in query.values()):
		raise api_core.ApiError(400, "bad_request", "duplicate index parameter")
	params = {key: values[0] for key, values in query.items()}
	if params.pop("format", "json") not in ("json", "text"):
		raise api_core.ApiError(400, "bad_request", "invalid index operation or format")
	return _index_call(kind, "query", project=params.pop("project", None), params=params)


def get_index_status(_ctx, query, kind):
	"""Report the last complete scan and indexed file count."""
	if set(query) - {"project"} or len(query.get("project", [None])) != 1:
		raise api_core.ApiError(400, "bad_request", "expected an optional project")
	return _index_call(kind, "status", project=query.get("project", [None])[0])


def post_index_update(ctx, body, kind, handler=None):
	"""Run the incremental indexer for all files or a set of project-relative files."""
	api_core._require_server(ctx, handler, body)
	paths = body.get("paths", [])
	if set(body) - {"server_id", "paths", "project"} or ("paths" in body and (
			not isinstance(paths, list) or not 1 <= len(paths) <= 100 or
			any(not isinstance(p, str) or not p.strip() or len(p) > 512 for p in paths))):
		raise api_core.ApiError(400, "bad_request", "expected server_id and optional paths (1-100 files, up to 512 characters each)")
	return 200, _index_call(kind, "update", paths=paths, project=body.get("project"))


def get_ledger_file(handler, query, file_id):
	"""Stream only the configured active file, bounded to its size at open."""
	path = os.path.abspath(shared.ledger.ledger_path())
	paths = shared.submod("question_paths")
	headers = {"Cross-Origin-Resource-Policy": "same-origin"}
	with contextlib.ExitStack() as stack:
		try:
			if query or file_id != snapshot_live.ledger_file(path)["id"]:
				raise ValueError("Unknown ledger")
			target = paths.QuestionPaths(shared.M.PROJECT).preview_path(path, regular_only=True)
			stream = stack.enter_context(shared.PC.picture_path(str(target)))
			remaining = os.fstat(stream.fileno()).st_size
		except (ValueError, OSError):
			return _send(handler, 404, b"This ledger file is unavailable for preview.\n", paths.PREVIEW_TEXT, headers)
		try:
			_send_headers(handler, 200, remaining, paths.PREVIEW_TEXT, headers)
			while remaining:
				chunk = stream.read(min(remaining, 65536))
				if not chunk:
					handler.close_connection = True
					return
				handler.wfile.write(chunk)
				remaining -= len(chunk)
		except OSError:
			handler.close_connection = True


_SEG = r"([^/]+)"
ROUTES = (
	("GET", r"/meta", api_reads.get_meta),
	("GET", r"/view-settings", api_views.get_view_settings),
	("PATCH", r"/view-settings", api_views.patch_view_settings),
	("GET", r"/panels", api_reads.get_panels),
	("GET", r"/panels/" + _SEG, api_reads.get_panel),
	("GET", r"/ledgers/([a-f0-9]{20})/file", get_ledger_file),
	("GET", r"/usage/tokens", api_reads.get_usage),
	("GET", r"/tasks", api_reads.get_tasks),
	("POST", r"/tasks", api_actions.post_task),
	("GET", r"/tasks/" + _SEG, api_reads.get_task),
	("PATCH", r"/tasks/" + _SEG, api_actions.patch_task),
	("POST", r"/tasks/" + _SEG + r"/(start|pause|resume|prioritize|reopen|close|approve-close|block-on-question)", api_actions.post_task_action),
	("POST", r"/workers/" + _SEG + r"/(pause|continue)", api_actions.post_worker_action),
	("GET", r"/questions", api_reads.get_questions),
	("POST", r"/questions", api_actions.post_question),
	("GET", r"/questions/search", api_reads.get_question_search),
	("GET", r"/questions/" + _SEG, api_reads.get_question),
	("GET", r"/questions/" + _SEG + r"/pictures/" + _SEG, api_reads.get_question_picture),
	("GET", r"/questions/" + _SEG + r"/file", api_reads.get_question_file),
	("POST", r"/questions/" + _SEG + r"/open-path", api_reads.post_question_open_path),
	("PATCH", r"/questions/" + _SEG + r"/bookmark", api_actions.patch_question_bookmark),
	("PATCH", r"/questions/" + _SEG + r"/read", api_actions.patch_question_read),
	("POST", r"/questions/" + _SEG + r"/(answer|close|followup|project|topic|review|export)", api_actions.post_question_action),
	("PATCH", r"/settings", api_actions.patch_settings),
	("GET", r"/task-loop/nudges", api_reads.get_nudges),
	("PATCH", r"/task-loop/nudges", api_actions.patch_nudges),
	("PUT", r"/providers/" + _SEG + r"/quota", api_actions.put_quota),
	("DELETE", r"/providers/" + _SEG + r"/quota", api_actions.delete_quota),
	("POST", r"/providers/" + _SEG + r"/context-limits", api_actions.post_context_limits),
	("POST", r"/providers/" + _SEG + r"/context-limits-seen", api_actions.post_context_limits_seen),
	("POST", r"/notes/" + _SEG + r"/comments", api_actions.post_note_comment),
	("GET", r"/inbox", api_reads.get_inbox),
	("GET", r"/compactions", api_reads.get_compactions),
	("GET", r"/agents/" + _SEG + r"/output", api_reads.get_agent_output),
	("GET", r"/agents/" + _SEG + r"/messages", api_reads.get_agent_messages),
	("POST", r"/agents/" + _SEG + r"/messages", api_reads.post_agent_message),
	("GET", r"/sqlite/consolidations", api_reads.get_consolidations),
	("POST", r"/sqlite/embeddings/rebuild", api_actions.post_rebuild_embeddings),
	("POST", r"/sqlite/consolidations/run", api_actions.post_consolidation_check),
	("GET", r"/sqlite/databases/(.+)", api_reads.get_database),
	("GET", r"/index/(code|docs)", get_index),
	("GET", r"/index/(code|docs)/status", get_index_status),
	("POST", r"/index/(code|docs)/update", post_index_update),
	("GET", r"/kit/update", api_reads.get_kit_update),
	("POST", r"/kit/upgrade", api_actions.post_kit_upgrade),
	("POST", r"/sqlite/ask-master", api_actions.post_search_setup),
	("POST", r"/server/(restart|shutdown)", api_actions.post_server_action),
)
_NEEDS_HANDLER = (api_actions.post_note_comment, api_actions.post_server_action, api_actions.post_kit_upgrade, api_actions.post_search_setup,
                  api_actions.post_consolidation_check, api_actions.post_rebuild_embeddings, post_index_update, api_reads.post_question_open_path)


def _match(method, route):
	"""(function, path args) for METHOD and ROUTE (path after the prefix); 404 or 405 ApiError when nothing matches."""
	allowed = []
	for verb, pattern, fn in ROUTES:
		m = re.fullmatch(pattern, route)
		if m:
			if verb == method:
				return fn, m.groups()
			allowed.append(verb)
	if allowed:
		raise api_core.ApiError(405, "method_not_allowed", method + " is not allowed here", {"Allow": ", ".join(sorted(set(allowed)))})
	raise api_core.ApiError(404, "not_found", "no such API resource")


def _send_headers(handler, status, length, content_type, headers):
	"""Send the common headers for a fixed-length response."""
	handler.send_response(status)
	handler.send_header("Content-Type", content_type)
	handler.send_header("Content-Length", str(length))
	handler.send_header("Cache-Control", "no-store")
	handler.send_header("X-Content-Type-Options", "nosniff")
	for key, value in (headers or {}).items():
		handler.send_header(key, value)
	handler.end_headers()


def _send(handler, status, body, content_type, headers=None):
	"""Write one complete response."""
	_send_headers(handler, status, len(body), content_type, headers)
	if body:
		handler.wfile.write(body)


def _send_json(handler, status, payload, headers=None):
	"""Write PAYLOAD as compact JSON."""
	body = bytearray()
	for chunk in api_core.json_chunks(payload):
		body.extend(chunk)
	_send(handler, status, body, "application/json; charset=utf-8", headers)


def _send_error(handler, err):
	"""Write the error envelope of ERR."""
	error = {"code": err.code, "message": err.message}
	if err.dropped:
		error["dropped"] = err.dropped
	_send_json(handler, err.status, {"ok": False, "error": error}, err.headers)


def _serve_page(handler, route):
	"""GET /v2/dashboard (the page), the redirects to it and /v2/assets/<file>."""
	if route in api_core.REDIRECT_PATHS:
		_send(handler, 302, b"", "text/plain; charset=utf-8", {"Location": api_core.PAGE_PATH})
		return
	if route == api_core.PAGE_PATH:
		name, ctype = "index.html", "text/html; charset=utf-8"
	else:
		name = route[len(api_core.ASSET_PREFIX):]
		ctype = api_core.ASSET_TYPES.get(name)
		if ctype is None:
			raise api_core.ApiError(404, "not_found", "no such asset")
	version, files = api_core._page_assets()
	if name not in files:
		raise api_core.ApiError(404, "not_found", "asset missing: " + name)
	body = files[name]
	if name == "index.html":	# the static title gets the project name, so that tabs of several projects differ without the script
		import html
		project = shared.P.home_project_name(shared.M.PROJECT, shared.M.CONFIG)
		if project and project.encode("utf-8") not in body.split(b"</title>")[0]:
			body = body.replace(b"<title>", ("<title>%s · " % html.escape(project)).encode("utf-8"), 1)
		settings = json.dumps(api_views.get_view_settings(None, None), separators=(",", ":")).replace("<", "\\u003c")
		body = body.replace(b'id="view-settings">{}', b'id="view-settings">' + settings.encode("ascii"), 1)
		stamp = version.encode("ascii")
		body = body.replace(b'name="smk-page-version" content=""', b'name="smk-page-version" content="' + stamp + b'"', 1)
		for asset in api_core.ASSET_TYPES:
			url = (api_core.ASSET_PREFIX + asset).encode("ascii")
			body = body.replace(url + b'"', url + b'?v=' + stamp + b'"', 1)
	_send(handler, 200, body, ctype, {"Referrer-Policy": "no-referrer"})


def _read_body(handler):
	"""Parsed JSON object body of a write ({} when empty); 400/413/415 ApiError on a bad body."""
	headers = handler.headers
	lengths = headers.get_all("Content-Length", ["0"]) if hasattr(headers, "get_all") else [headers.get("Content-Length", "0")]
	if "Transfer-Encoding" in headers or len(lengths) != 1 or not re.fullmatch("[0-9]{1,10}", lengths[0]):
		raise api_core.ApiError(400, "bad_request", "invalid Content-Length")
	length = int(lengths[0])
	if length > api_core.MAX_BODY:
		raise api_core.ApiError(413, "too_large", "body must be at most %d bytes" % api_core.MAX_BODY)
	if length == 0:
		return {}
	if (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() != "application/json":
		raise api_core.ApiError(415, "unsupported_media_type","Content-Type must be application/json")
	try:
		raw = handler.rfile.read(length)
		if len(raw) != length:
			raise api_core.ApiError(400, "bad_request", "incomplete request body")
		data = json.loads(raw.decode("utf-8"))
		json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")  # reject non-finite numbers and lone surrogates
	except (socket.timeout, TimeoutError):
		raise api_core.ApiError(408, "timeout", "request body timed out")
	except (ValueError, RecursionError):
		raise api_core.ApiError(400, "bad_request", "invalid JSON body")
	if not isinstance(data, dict):
		raise api_core.ApiError(400, "bad_request", "JSON object required")
	return data


def _project_read(fn, ctx, query, args):
	"""Resolve the installation before reading any snapshot or looking up a local task or question number."""
	if len(query["project"]) != 1:
		raise api_core.ApiError(400, "bad_request", "Choose one project.")
	key = query["project"][0]
	if key == "all" or shared.M.PROJECTS and key in shared.M.PROJECTS.rows:
		return fn(ctx, query, *args)
	home, rows = machine.catalog()
	selected = machine.resolve(key, home, rows)
	if not selected:
		query.pop("project")
		return fn(ctx, query, *args)
	row = rows[selected]
	if fn is api_reads.get_panels:
		return dict(machine.aggregate(ctx, query, row), machine_projects=machine.names(home, rows))
	if fn in (api_reads.get_tasks, api_reads.get_questions, api_reads.get_panel):
		spec = args[0] if args else "tasks" if fn is api_reads.get_tasks else "questions"
		return machine.panels(row, [spec])[spec]
	raise api_core.ApiError(400, "bad_request", "This read is unavailable for an independent project.")


@contextlib.contextmanager
def _question_lock(lock):
	"""Bound the queue before a question writer even starts."""
	if not lock.acquire(timeout=2):
		raise api_core.ApiError(503, "busy", "Question not saved. The dashboard is busy. Try again shortly.")
	try:
		yield
	finally:
		lock.release()


def handle(handler, method, ctx):
	"""Answer one request for the v2 page or API. CTX: server_id, command, write_lock, restarting, shutting_down.

	The caller has already checked the Host header. After a successful restart or shutdown the server is stopped here."""
	try:
		try:
			split = urllib.parse.urlsplit(handler.path)
		except ValueError:
			raise api_core.ApiError(400, "bad_request", "invalid request target")
		route = split.path
		if len(split.query) > api_core.MAX_BODY or split.query.count("&") >= 100:
			raise api_core.ApiError(400, "bad_request", "query too large")
		if not api_core.owns(route):
			raise api_core.ApiError(404, "not_found", "not found")
		if not route.startswith(api_core.PREFIX):
			if method != "GET":
				raise api_core.ApiError(405, "method_not_allowed", "the page is read-only", {"Allow": "GET"})
			_serve_page(handler, route)
			return
		fn, args = _match(method, route[len(api_core.PREFIX):] or "/")
		index = fn in (get_index, get_index_status, post_index_update)
		if index and method != "GET" and split.query:
			raise api_core.ApiError(400, "bad_request", "invalid index query string")
		if method == "GET":
			if fn is get_ledger_file:
				return fn(handler, split.query, *args)
			query = urllib.parse.parse_qs(split.query, keep_blank_values=index or fn in (api_reads.get_question_picture, api_reads.get_question_file, api_reads.get_question_search))
			with shared.ledger.fact_cache.using(ctx.get("fact_cache")) if fn is api_reads.get_question else contextlib.nullcontext():
				data = _project_read(fn, ctx, query, args) if "project" in query and not index and fn is not api_reads.get_question_search else fn(ctx, query, *args)
			if fn in (api_reads.get_question_picture, api_reads.get_question_file):
				status, body, mime = (200, *data) if fn is api_reads.get_question_picture else data
				_send(handler, status, body, mime, {"Cross-Origin-Resource-Policy": "same-origin"})
				return
			plain = fn is get_index and query.get("format") == ["text"]
			if plain:
				data = data["text"]
			ver = api_core.version_of(data)
			if handler.headers.get("If-None-Match") == ver:
				_send(handler, 304, b"", "text/plain; charset=utf-8" if plain else "application/json; charset=utf-8", {"ETag": ver})
				return
			if plain:
				_send(handler, 200, data.encode("utf-8"), "text/plain; charset=utf-8", {"ETag": ver})
				return
			_send_json(handler, 200, {"ok": True, "data": data, "version": ver}, {"ETag": ver})
			return
		origin = handler.headers.get("Origin") or ""
		port = handler.server.server_port
		if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
			raise api_core.ApiError(403, "forbidden", "cross-origin request blocked")
		body = _read_body(handler)
		if "project" in urllib.parse.parse_qs(split.query) or any(str(body.get(k, "")).startswith("machine:") for k in ("project", "project_id")):
			raise api_core.ApiError(400, "bad_request", "Independent projects are read-only. Make changes in the owning project.")
		call_ctx = dict(ctx)
		lock = _index_write() if fn in (post_index_update, api_actions.post_consolidation_check) else ctx["write_lock"]
		if fn in (api_actions.post_question, api_actions.post_question_action, api_actions.patch_question_bookmark, api_actions.patch_question_read):
			lock = _question_lock(lock)
		with lock:
			if ctx["restarting"].is_set():
				raise api_core.ApiError(409, "conflict", "dashboard is restarting")
			extra = {"handler": handler} if fn in _NEEDS_HANDLER else {}
			try:
				answer = fn is api_actions.post_question_action and args[-1] == "answer"
				with shared.ledger.fact_cache.using(ctx.get("fact_cache")) if answer else contextlib.nullcontext():
					status, data = fn(call_ctx, body, *args, **extra)
			finally:	# a secondary write can fail after the ledger committed
				if fn is not api_views.patch_view_settings:
					api_core._invalidate()
			after = call_ctx.get("after")
			if after:
				ctx["restarting"].set()	# rejects further writes; shutting_down also suppresses the re-exec
				if after == "shutdown":
					ctx["shutting_down"].set()
		try:
			_send_json(handler, status, {"ok": True, "data": data})
			if after:
				handler.wfile.flush()
		except OSError:
			return	# the write committed, never try a second response
		finally:
			if after:
				handler.server.shutdown()
	except api_core.ApiError as err:
		_send_error(handler, err)
	except Exception as ex:	# a bad state value must answer with a JSON error, not a closed connection
		try:
			_send_error(handler, api_core.ApiError(500, "internal_error", api_core.internal_error("request", ex)))
		except Exception:
			pass
