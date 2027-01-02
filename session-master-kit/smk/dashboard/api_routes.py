"""Dashboard REST API v2: the route table, request dispatch and page serving."""
from concurrent.futures import Future
import contextlib
import html
import json
import os
import re
import socket
import threading
import time
import urllib.parse

from smk.base.binding import for_master
from smk.base.errors import KitError
from smk.dashboard import revision
from smk.dashboard import api_actions
from smk.dashboard import api_core
from smk.dashboard import api_loop, api_reads
from smk.dashboard import api_views
from smk.dashboard import machine
from smk.dashboard import projects_panel
from smk.dashboard import queue_api
from smk.dashboard import receipts
from smk.dashboard import shared
from smk.dashboard import snapshot_live
from smk.upkeep import perf


_INDEX_LOCK = threading.Lock()
_REPORT_LOCK = threading.Lock()
_REPORTS = {}


def _report(key, read):
	"""Share only overlapping calculations. Each caller checks its own ETag and writes its own response."""
	with _REPORT_LOCK:
		pending = _REPORTS.get(key)
		if pending is None:
			pending = _REPORTS[key] = Future()
			leader = True
		else:
			leader = False
	if not leader:
		return pending.result()
	try:
		body = api_core.encode_json(read())
		pending.set_result((body, api_core.version_tag(body)))
	except BaseException as ex:
		pending.set_exception(ex)
		raise
	finally:
		with _REPORT_LOCK:
			del _REPORTS[key]
	return pending.result()


@contextlib.contextmanager
def _index_write():
	"""Serialize consolidation checks without queuing callers or holding the dashboard write lock."""
	if not _INDEX_LOCK.acquire(blocking=False):
		raise api_core.ApiError(409, "busy", "A consolidation check is already running.")
	try:
		yield
	finally:
		_INDEX_LOCK.release()


def get_log_search(_ctx, query):
	"""Search what was said in the questions and tasks of the serving ledger. No log and no index is read."""
	from smk.search import ledger_turns
	text, project = query.get("q", [""])[0], query.get("project", ["all"])[0]
	if set(query) - {"q", "project"} or any(len(values) != 1 for values in query.values()) or not text.strip() or len(text) > 4000:
		raise api_core.ApiError(400, "bad_request", "expected one search query of 1 to 4000 characters and optional project")
	row = shared.listed_row(project)
	if not row and project not in ("", "all"):
		raise api_core.ApiError(400, "bad_request", "unknown project")
	try:
		return ledger_turns.search(shared.ledger.ledger_path(), text, row and shared.listed_label(row))
	except KitError:	# without the exclusions nothing may be shown
		return {"items": [], "more": False, "notice": "The log_search settings or the ledger cannot be read. Nothing was searched."}


def _ledger_target(file_id):
	"""Resolve only the serving dashboard's configured, accessible ledger."""
	path = os.path.abspath(shared.ledger.ledger_path())
	if file_id != snapshot_live.ledger_file(path)["id"]:
		raise ValueError("Unknown ledger")
	from smk.ledger import question_paths
	return for_master(question_paths, shared.submod).QuestionPaths(shared.M.PROJECT).preview_path(path, regular_only=True)


def post_ledger_snapshot(ctx, body, file_id, handler=None):
	"""Compact the active ledger without accepting a path or project from the request."""
	api_core._require_server(ctx, handler, body)
	if set(body) != {"server_id"} or urllib.parse.urlsplit(handler.path).query:
		raise api_core.ApiError(400, "bad_request", "expected only server_id")
	try:
		target = _ledger_target(file_id)
		path = shared.PC.checked_write_path(shared.ledger.ledger_path())
		shared.PC.checked_write_path(path + ".flock")
		folder = target.with_name(target.name + ".history")
		if folder.resolve() != folder:
			raise ValueError("Redirected ledger history")
		if folder.exists():
			for part in folder.iterdir():
				if part.suffix in (".jsonl", ".snapshot", ".past"):
					shared.PC.checked_write_path(str(part))
	except (ValueError, OSError, RuntimeError):
		raise api_core.ApiError(404, "not_found", "This ledger is unavailable.")
	try:
		return 200, dict(created=shared.ledger.create_snapshot())
	except shared.PC.state_files().LockTimeout:
		raise api_core.ApiError(503, "busy", "The ledger is busy. Try again shortly.")


def get_ledger_file(handler, query, file_id):
	"""Stream only the configured active file, bounded to its size at open."""
	from smk.ledger import question_paths
	paths = for_master(question_paths, shared.submod)
	headers = {"Cross-Origin-Resource-Policy": "same-origin"}
	with contextlib.ExitStack() as stack:
		try:
			if query:
				raise ValueError("Unknown ledger")
			target = _ledger_target(file_id)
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
	("GET", r"/revision", revision.get_revision),
	("GET", r"/view-settings", api_views.get_view_settings),
	("PATCH", r"/view-settings", api_views.patch_view_settings),
	("GET", r"/panels", revision.get_panels),
	("GET", r"/panels/" + _SEG, api_reads.get_panel),
	("GET", r"/ledgers/([a-f0-9]{20})/file", get_ledger_file),
	("POST", r"/ledgers/([a-f0-9]{20})/snapshot", post_ledger_snapshot),
	("GET", r"/usage/tokens", api_reads.get_usage),
	("GET", r"/tasks", api_reads.get_tasks),
	("POST", r"/tasks", api_actions.post_task),
	("GET", r"/tasks/" + _SEG, api_reads.get_task),
	("PATCH", r"/tasks/" + _SEG, api_actions.patch_task),
	("POST", r"/tasks/" + _SEG + r"/(start|pause|resume|prioritize|reopen|close|approve-close|block-on-question)", api_actions.post_task_action),
	("GET", r"/questions", api_reads.get_questions),
	("POST", r"/questions", api_actions.post_question),
	("GET", r"/questions/search", api_reads.get_question_search),
	("GET", r"/logs/search", get_log_search),
	("GET", r"/questions/" + _SEG, api_reads.get_question),
	("GET", r"/questions/" + _SEG + r"/pictures/" + _SEG, api_reads.get_question_picture),
	("GET", r"/questions/" + _SEG + r"/file", api_reads.get_question_file),
	("GET", r"/questions/" + _SEG + r"/scripts", api_reads.get_question_scripts),
	("POST", r"/questions/" + _SEG + r"/scripts/([a-f0-9]+)/(start|stop)", api_actions.post_question_script),
	("POST", r"/questions/" + _SEG + r"/open-path", api_reads.post_question_open_path),
	("PATCH", r"/questions/" + _SEG + r"/bookmark", api_actions.patch_question_bookmark),
	("PATCH", r"/tasks/" + _SEG + r"/bookmark", api_actions.patch_task_bookmark),
	("PATCH", r"/questions/" + _SEG + r"/read", api_actions.patch_question_read),
	("PATCH", r"/questions/" + _SEG + r"/title", api_actions.patch_question_title),
	("POST", r"/questions/" + _SEG + r"/(answer|close|followup|project|topic|review|export|merge|split)", api_actions.post_question_action),
	("PATCH", r"/settings", api_actions.patch_settings),
	("GET", r"/task-loop/nudges", api_reads.get_nudges),
	("GET", r"/task-loop/cron", api_loop.get_cron),
	("GET", r"/task-loop/today", api_loop.get_today),
	("PATCH", r"/task-loop/nudges", api_actions.patch_nudges),
	("PUT", r"/providers/" + _SEG + r"/quota", api_actions.put_quota),
	("DELETE", r"/providers/" + _SEG + r"/quota", api_actions.delete_quota),
	("POST", r"/providers/" + _SEG + r"/context-limits", api_actions.post_context_limits),
	("POST", r"/providers/" + _SEG + r"/context-limits-seen", api_actions.post_context_limits_seen),
	("POST", r"/notes/" + _SEG + r"/comments", api_actions.post_note_comment),
	("GET", r"/inbox", api_reads.get_inbox),
	("GET", r"/queue", queue_api.get_queue),
	("GET", r"/queue/log", queue_api.get_log),
	("GET", r"/queue/metrics", queue_api.get_metrics),
	("POST", r"/queue/action", queue_api.post_action),
	("GET", r"/compactions", api_reads.get_compactions),
	("GET", r"/agents/" + _SEG + r"/output", api_reads.get_agent_output),
	("GET", r"/agents/" + _SEG + r"/messages", api_reads.get_agent_messages),
	("POST", r"/agents/" + _SEG + r"/messages", api_reads.post_agent_message),
	("GET", r"/sqlite/consolidations", api_reads.get_consolidations),
	("POST", r"/sqlite/embeddings/rebuild", api_actions.post_rebuild_embeddings),
	("POST", r"/sqlite/consolidations/run", api_actions.post_consolidation_check),
	("GET", r"/sqlite/databases/(.+)", api_reads.get_database),
	("GET", r"/kit/update", api_reads.get_kit_update),
	("POST", r"/kit/upgrade", api_actions.post_kit_upgrade),
	("POST", r"/git-setting", projects_panel.post_git_setting),
	("POST", r"/context/ask-master", api_actions.post_context_advice),
	("POST", r"/context/skip-smk", api_actions.post_skip_smk),
	("POST", r"/context/(ignore|show-again)", api_actions.post_warning_ignore),
	("POST", r"/hooks/preview", api_actions.post_hooks_preview),
	("POST", r"/hooks/apply", api_actions.post_hooks_apply),
	("POST", r"/tools/preview", api_actions.post_tools_preview),
	("POST", r"/tools/apply", api_actions.post_tools_apply),
	("POST", r"/sqlite/ask-master", api_actions.post_search_setup),
	("POST", r"/sqlite/leftovers/ask-master", api_actions.post_sqlite_leftovers),
	("POST", r"/server/(restart|shutdown)", api_actions.post_server_action),
	("POST", r"/perf", api_actions.post_perf),
)
_NEEDS_HANDLER = (api_actions.post_note_comment, api_actions.post_server_action, api_actions.post_kit_upgrade, api_actions.post_search_setup, api_actions.post_sqlite_leftovers,
                  api_actions.post_consolidation_check, api_actions.post_rebuild_embeddings, api_reads.post_question_open_path,
                  api_actions.patch_question_title, api_actions.post_context_advice, api_actions.post_skip_smk, api_actions.post_hooks_preview, api_actions.post_hooks_apply,
                  api_actions.post_tools_preview, api_actions.post_tools_apply, api_actions.post_warning_ignore,
                  api_actions.post_question_script, post_ledger_snapshot,
                  projects_panel.post_git_setting, api_actions.post_perf)

_NEEDS_HANDLER += (queue_api.post_action,)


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
	perf.note("status", status)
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
	perf.note("size", len(body))
	_send_headers(handler, status, len(body), content_type, headers)
	if body:
		handler.wfile.write(body)


def _send_json(handler, status, payload, headers=None):
	"""Write PAYLOAD (a value, or the bytes of one that is encoded already) as compact JSON."""
	body = payload if isinstance(payload, bytes) else api_core.encode_json(payload)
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


_TRIGGER_RETRY_SUFFIX = b',"allow_trigger":true}'  # JSON.stringify adds this field last


def _read_body(handler, limit=None, *, trigger_retry=False):
	"""Parsed JSON object body of a write ({} when empty); 400/413/415 ApiError on a bad body."""
	headers = handler.headers
	lengths = headers.get_all("Content-Length", ["0"]) if hasattr(headers, "get_all") else [headers.get("Content-Length", "0")]
	if "Transfer-Encoding" in headers or len(lengths) != 1 or not re.fullmatch("[0-9]{1,10}", lengths[0]):
		raise api_core.ApiError(400, "bad_request", "invalid Content-Length")
	length = int(lengths[0])
	limit = limit or api_core.MAX_BODY
	overflow = None
	if length > limit:
		overflow = api_core.ApiError(413, "too_large", "The request is too large: the body must be at most %d bytes (it has %d)" % (limit, length))
		if not trigger_retry or length > limit + len(_TRIGGER_RETRY_SUFFIX) - 1:
			raise overflow
	if length == 0:
		return {}
	if (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() != "application/json":
		raise api_core.ApiError(415, "unsupported_media_type","Content-Type must be application/json")
	try:
		raw = handler.rfile.read(length)
		if len(raw) != length:
			raise api_core.ApiError(400, "bad_request", "incomplete request body")
		if overflow and not raw.endswith(_TRIGGER_RETRY_SUFFIX):
			raise overflow  # the closing brace was already counted in the original body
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
	if key == "all" or shared.listed_row(key) or shared.M.PROJECTS and key in shared.M.PROJECTS.rows:
		return fn(ctx, query, *args)
	home, rows = machine.catalog()
	selected = machine.resolve(key, home, rows)
	if not selected:
		query.pop("project")
		return fn(ctx, query, *args)
	row = rows[selected]
	if fn in (api_reads.get_panels, revision.get_panels):
		answer = machine.aggregate(ctx, query, row)
		answer["machine_projects"] = machine.names(home, rows)
		return answer
	if fn in (api_reads.get_tasks, api_reads.get_questions, api_reads.get_panel):
		spec = args[0] if args else "tasks" if fn is api_reads.get_tasks else "questions"
		return machine.panels(row, [spec])[spec]
	raise api_core.ApiError(400, "bad_request", "This read is unavailable for an independent project.")


@contextlib.contextmanager
def _question_lock(lock):
	"""Bound the queue before a question writer even starts."""
	start = time.monotonic()
	free = lock.acquire(timeout=2)
	perf.waited(time.monotonic() - start)
	if not free:
		raise api_core.ApiError(503, "busy", "Not saved. The dashboard is busy. Try again shortly.")
	try:
		yield
	finally:
		lock.release()


def _busy(ex):
	"""The 503 answer for a lock that stayed busy, raised here or reported by a command; None for any other error."""
	if isinstance(ex, shared.PC.state_files().LockTimeout) or \
	   isinstance(ex, api_core.ApiError) and ex.status == 422 and "is locked by another process (waited" in ex.message:
		return api_core.ApiError(503, "busy", "Not saved. The writer is busy. Try again shortly.")
	return None


def handle(handler, method, ctx):
	"""Answer one request and log how long it took."""
	marks, start = perf.begin(), time.monotonic()
	try:
		_handle(handler, method, ctx)
	finally:
		perf.end()
		perf.request(marks, time.monotonic() - start)


def _handle(handler, method, ctx):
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
		if fn is not api_actions.post_perf:	# the log does not log itself
			perf.note("name", fn.__name__)
		if method == "GET":
			if fn is get_ledger_file:
				return fn(handler, split.query, *args)
			query = urllib.parse.parse_qs(split.query, keep_blank_values=fn in (api_reads.get_question_picture, api_reads.get_question_file, api_reads.get_question_search, get_log_search))
			def read():
				"""Compute the resource after resolving its project."""
				return _project_read(fn, ctx, query, args) if "project" in query and fn not in (api_reads.get_question_search, get_log_search) else fn(ctx, query, *args)
			if fn in (api_reads.get_tasks, queue_api.get_queue):
				with api_core._MEMO["lock"]:
					if fn is api_reads.get_tasks:
						api_core._check_ledger()
					key = (id(ctx), handler.path, api_core._MEMO["writes"])
				body, ver = _report(key, read)
			else:
				data = read()
				if fn in (api_reads.get_question_picture, api_reads.get_question_file):
					status, body, mime = (200, *data) if fn is api_reads.get_question_picture else data
					_send(handler, status, body, mime, {"Cross-Origin-Resource-Policy": "same-origin"})
					return
				body = data.encode() if isinstance(data, api_core.Panels) else api_core.encode_json(data)	# once, for the tag and the answer
				ver = api_core.version_tag(body)
			if handler.headers.get("If-None-Match") == ver:
				_send(handler, 304, b"", "application/json; charset=utf-8", {"ETag": ver})
				return
			answer = b'{"ok":true,"data":%s,"version":%s}' % (body, api_core.encode_json(ver))
			api_core._check_size(len(answer))
			_send_json(handler, 200, answer, {"ETag": ver})
			return
		origin = handler.headers.get("Origin") or ""
		port = handler.server.server_port
		if origin and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
			raise api_core.ApiError(403, "forbidden", "cross-origin request blocked")
		trigger_retry = fn is api_actions.post_question or fn is api_actions.post_question_action and args[-1] in api_actions.TRIGGER_TEXT_FIELDS
		body = _read_body(handler, api_core.ROUTE_MAX_BODY.get((method, route[len(api_core.PREFIX):])), trigger_retry=trigger_retry)
		if "project" in urllib.parse.parse_qs(split.query) or any(str(body.get(k, "")).startswith("machine:") for k in ("project", "project_id")):
			raise api_core.ApiError(400, "bad_request", "Independent projects are read-only. Make changes in the owning project.")
		if fn is api_actions.post_perf:	# changes nothing: no writer lock, the snapshots stay
			status, data = fn(ctx, body, handler=handler)
			_send_json(handler, status, {"ok": True, "data": data})
			return
		call_ctx = dict(ctx)
		lock = _index_write() if fn is api_actions.post_consolidation_check else ctx["write_lock"]
		question = fn in (api_actions.post_question, api_actions.post_question_action, api_actions.patch_question_bookmark, api_actions.patch_task_bookmark,
		                  api_actions.patch_question_read, api_actions.patch_question_title)
		if question:
			lock = _question_lock(lock)
		with perf.locked(lock):
			if ctx["restarting"].is_set():
				raise api_core.ApiError(409, "conflict", "dashboard is restarting")
			extra = {"handler": handler} if fn in _NEEDS_HANDLER else {}
			rid = handler.headers.get("X-SMK-Request-Id") or ""
			if not receipts.ID.fullmatch(rid) or fn is api_views.patch_view_settings:	# the same view patch can be applied twice
				rid = ""
			age = handler.headers.get("X-SMK-Request-Age") or ""	# milliseconds since the first try; none on that one
			kept = receipts.begin(rid, receipts.mark(method, route, body), int(age) / 1000 if age.isdecimal() else 0) if rid else None
			if kept:	# saved before: the same answer, nothing runs
				_send_json(handler, kept[0], {"ok": True, "data": kept[1]})
				return
			try:
				status, data = fn(call_ctx, body, *args, **extra)
			except Exception as ex:
				err = _busy(ex) or ex
				# A refusal and a busy lock wrote nothing; after any other fault the id stays without an answer.
				if rid and isinstance(err, api_core.ApiError) and (err.status < 500 or err.code == "busy"):
					receipts.drop(rid)
				raise err
			else:
				if rid:
					receipts.done(rid, status, data)
			finally:	# a secondary write can fail after the ledger committed
				if fn is not api_views.patch_view_settings:
					api_core._invalidate(stats=not question)	# a question changes no statistics: they are not counted anew
			after = call_ctx.get("after")
			if after:
				ctx["restarting"].set()	# rejects further writes; shutting_down also suppresses the re-exec
				if after == "shutdown":
					from smk.base import platform_compat as PC
					from smk.session import home
					PC.state_files().write_file(os.path.join(home.KIT_STATE, "dashboard.stopped"), "stopped\n")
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
			_send_error(handler, api_core.ledger_error(ex) or api_core.ApiError(500, "internal_error", api_core.internal_error("request", ex)))
		except Exception:
			pass
