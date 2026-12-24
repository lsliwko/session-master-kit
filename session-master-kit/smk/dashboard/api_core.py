"""Dashboard REST API v2: constants, snapshot access and the provider list."""
import hashlib
import json
import os
import re
import sys
import threading
import time
import weakref

from smk.base import bounds
from smk.dashboard import provider_limits
from smk.dashboard import shared
from smk.dashboard import snapshot
from smk.dashboard import snapshot_cache
from smk.dashboard import snapshot_live


ASSET_DIR = os.path.join(shared.KIT_DIR, "assets", "v2")
PREFIX = "/api/v2"
PAGE_PATH = "/v2/dashboard"
REDIRECT_PATHS = ("/", "/index.html", "/v2", "/v2/", PAGE_PATH + "/")	# answered with a redirect to PAGE_PATH
ASSET_PREFIX = "/v2/assets/"
ASSET_TYPES = {"app.js": "application/javascript; charset=utf-8", "app.css": "text/css; charset=utf-8"}
_PAGE_FILES = {name: os.path.join(ASSET_DIR, name) for name in ("index.html", *ASSET_TYPES)}
_PAGE_CACHE_LOCK = threading.Lock()
_PAGE_CACHE = (None, "", {})
MAX_BODY = 16384
# The reminder list is saved whole: its limit is what REMINDER_ROWS_MAX full rows can take (6 bytes per escaped character).
ROUTE_MAX_BODY = {("PATCH", "/task-loop/nudges"): bounds.REMINDER_ROWS_MAX * (6 * bounds.REMINDER_MAX + 1024)}
MAX_JSON = 16 * 1024 * 1024
SNAPSHOT_MAX_AGE_S = 2.0	# requests of one refresh round (aggregate read + chart reads) share one snapshot computation
USAGE_RANGES = (("24h", "24 hours", 1), ("7d", "7 days", 7), ("14d", "14 days", 14), ("30d", "30 days", 30))
TASK_PRIORITIES = ("low", "medium", "high", "critical")
TASK_OUTCOMES = ("done", "cancelled", "superseded", "duplicate", "failed")
QUOTA_WINDOWS = ("weekly", "daily", "5h", "rolling", "monthly")
# What an open task allows in each state: the page shows these buttons, POST /tasks/{id}/{action} answers 409 for the others.
TASK_STATE_ACTIONS = {
	"in_progress": ("pause", "prioritize", "close"),
	"review": ("pause", "prioritize", "approve-close", "close"),
	"done": ("close",),	# progress says done, the ledger entry is still open
	"paused": ("start", "resume", "prioritize", "close"),
	"postrelease": ("resume", "prioritize", "close"),
	"prerelease": ("resume", "close"),
	"waiting": ("resume", "prioritize", "close"),	# state blocked by t-block (`waits_for`): resume ends the wait
}
TASK_DEFAULT_ACTIONS = ("start", "pause", "prioritize", "close")	# idle, blocked, failed
TASK_LIST_OMIT = ("history", "fields", "task", "extra_instructions")	# long fields: served by GET /tasks/{id} only
SETTINGS_KEYS = ("enabled_providers", "follow_master_only", "quota_thresholds", "model_tiers", "provider_rules",
                 "delegation_instructions", "apply_default_rules", "ollama_embed_model", "semantic_docs", "semantic_questions",
                 "suggest_doc_consolidations", "agent_launch_modes", "self_compaction")
_MEMO = {"lock": threading.Lock(), "at": 0.0, "snap": None, "writes": 0, "live_lock": threading.Lock(), "live_at": 0.0, "live": None,
         "live_done": weakref.WeakKeyDictionary()}	# reader lock -> (live part, time) its last leader collected


class ApiError(Exception):
	"""An API failure: HTTP status, machine-readable code and a message for people."""

	def __init__(self, status, code, message, headers=None, *, dropped=()):
		"""Keep the error response metadata and any discarded settings paths."""
		Exception.__init__(self, message)
		self.status, self.code, self.message, self.headers = status, code, message, headers or {}
		self.dropped = dropped


def internal_error(area, error):
	"""Correlate a public error with a local category without printing exception data."""
	ref = os.urandom(6).hex()
	category = type(error).__name__ if type(error).__module__ == "builtins" else "Exception"
	print("dashboard: %s failed (%s, %s)" % (area, category, ref), file=sys.stderr)
	return "%s failed (reference %s)" % (area, ref)


_LEDGER_ERRORS = ("Ledger database:", "Invalid ledger revision", "Broken ledger history", "Invalid active ledger sequence")


def ledger_error(error):
	"""A ledger KitError names the damaged event and the fix: show its text with the ledger file by its project path (its file name
	when it lies outside the project), other project paths relative and state paths as <state>/...; None (stay opaque) for other
	errors or when another absolute path remains."""
	text = str(error)
	if type(error).__name__ != "KitError" or not text.startswith(_LEDGER_ERRORS):
		return None
	try:
		ledger = os.path.abspath(shared.ledger.ledger_path())
	except Exception:	# no ledger configured: only the folder roots below apply
		ledger = None
	roots = []
	if ledger:
		project = getattr(shared.M, "PROJECT", None)
		inside = isinstance(project, str) and os.path.realpath(ledger).startswith(os.path.join(os.path.realpath(project), ""))
		name = os.path.relpath(os.path.realpath(ledger), os.path.realpath(project)) if inside else os.path.basename(ledger)
		roots += [(form, name) for form in {ledger, os.path.realpath(ledger)}]
	for root, label in ((getattr(shared.M, "STATE", None), "<state>/"), (getattr(shared.M, "PROJECT", None), "")):
		if isinstance(root, str) and os.path.isabs(root):
			roots += [(os.path.join(form, ""), label) for form in {os.path.abspath(root), os.path.realpath(root)}]
	for prefix, label in sorted(roots, key=lambda r: -len(r[0])):
		text = text.replace(prefix, label)
	if re.search(r"(?:^|[\s(,:'\"])(?:/|[A-Za-z]:[\\/]|\\\\)", text):
		return None
	return ApiError(500, "ledger_error", text)


def owns(path):
	"""True when PATH belongs to the v2 page, its assets or the v2 API."""
	route = path.split("?", 1)[0]
	return route == PAGE_PATH or route in REDIRECT_PATHS or route.startswith(ASSET_PREFIX) or route == PREFIX or route.startswith(PREFIX + "/")


def registered_providers():
	"""Provider ids in registration order, from the provider registry's iterator (the one place this module lists providers)."""
	return [str(p.NAME) for p in shared.P.iter_providers()]


def _provider_list():
	"""[{id, label}] for every registered provider."""
	return [{"id": pid, "label": provider_limits._PROVIDER_LABELS.get(pid) or pid} for pid in registered_providers()]


def _retire_snapshots():
	"""Retire both responses and the live reader lock together under the memo lock."""
	_MEMO["snap"] = _MEMO["live"] = None
	_MEMO["live_lock"] = threading.Lock()
	_MEMO["writes"] = snapshot_cache.invalidate_sources()


def _check_ledger():
	"""Discard both snapshots after a CLI write. Called with the memo lock held, before starting a read."""
	plugin = os.path.join(shared.M.STATE, "plugins", "task_progress")
	stamp = snapshot_cache._file_sig(shared.ledger.ledger_path(), shared.ledger.q_path(), shared.ledger.t_path(),
	                               shared.submod("question_topics").state_path(), shared.M.PROCS,
	                               os.path.join(plugin, "reconcile.json"), os.path.join(shared.M.STATE, "observations"),
	                               os.path.join(shared.M.STATE, "recurring-nudges.json"))
	if shared.refresh_projects() or stamp != _MEMO.get("ledger"):	# a changed project list counts like a write
		_MEMO["ledger"] = stamp
		_retire_snapshots()


def _memo(name, at):
	"""The reused snapshot NAME ("snap" or "live") while it is younger than SNAPSHOT_MAX_AGE_S, else None. The caller holds the lock."""
	return _MEMO[name] if _MEMO[name] is not None and time.time() - _MEMO[at] < SNAPSHOT_MAX_AGE_S else None


def _snapshot():
	"""The dashboard snapshot, reused for SNAPSHOT_MAX_AGE_S so one refresh round computes it once. The live part read just before
	is not collected again."""
	with _MEMO["lock"]:
		_check_ledger()
		snap, live, writes = _memo("snap", "at"), _memo("live", "live_at"), _MEMO["writes"]
	if snap is not None:
		return snap
	with snapshot_cache.generation(writes):
		if live is None:
			snap = snapshot.shared_snapshot()
		else:
			snap = dict(snapshot.shared_snapshot(live), **{k: v for k, v in live.items() if k not in ("context", "generated_at") and not k.startswith("_")})
	with _MEMO["lock"]:
		if _MEMO["writes"] == writes:	# a write that ran meanwhile makes this snapshot stale: do not keep it
			_MEMO["snap"], _MEMO["at"] = snap, time.time()
	return snap


def _live_snapshot():
	"""The quick part of the snapshot (LIVE_PANELS and single tasks or questions need no more), reused like _snapshot(); never waits
	for a statistics computation."""
	while True:
		with _MEMO["lock"]:
			_check_ledger()
			lock = _MEMO["live_lock"]
		with lock:
			with _MEMO["lock"]:
				if lock is not _MEMO["live_lock"]:
					# Readers queued before the write share their leader's collection instead of queueing behind the next one.
					done = _MEMO["live_done"].get(lock)
					if done is not None and time.time() - done[1] < SNAPSHOT_MAX_AGE_S:
						return done[0]
					continue
				snap, writes = _memo("snap", "at") or _memo("live", "live_at"), _MEMO["writes"]
			if snap is None:
				with snapshot_cache.generation(writes):
					snap = snapshot_live.live_snapshot()
				with _MEMO["lock"]:
					_MEMO["live_done"][lock] = snap, time.time()
					if _MEMO["writes"] == writes:
						_MEMO["live"], _MEMO["live_at"] = snap, time.time()
			return snap


def _invalidate():
	"""Drop the reused snapshots after a write so the next read shows the change."""
	with _MEMO["lock"]:
		_retire_snapshots()


def encode_json(data):
	"""DATA as compact ASCII JSON bytes, made in one pass by the C encoder; 503 above MAX_JSON."""
	text = json.JSONEncoder(separators=(",", ":"), default=str).encode(data)
	_check_size(len(text))	# ensure_ascii is on: characters are bytes
	return text.encode("ascii")


def _check_size(length):
	"""Refuse an answer of LENGTH bytes above MAX_JSON."""
	if length > MAX_JSON:
		raise ApiError(503, "unavailable", "JSON response too large. Request fewer items.")


def version_tag(body):
	"""Version tag (quoted, ETag form) of the encoded value BODY."""
	return '"' + hashlib.sha256(body).hexdigest()[:20] + '"'


def version_of(data):
	"""Version tag of a JSON-serialisable value."""
	return version_tag(encode_json(data))


class Panels(dict):
	"""A /panels answer that keeps the encoded data of its panels (ready: spec -> bytes), so that they are not encoded again."""

	def __init__(self, fields, ready):
		"""Keep the panel fields together with READY, the flag for a complete answer."""
		super().__init__(fields)
		self.ready = ready

	def encode(self):
		"""The bytes encode_json(self) would give."""
		parts = []
		for spec, entry in self["panels"].items():
			data = self.ready.get(spec)
			value = encode_json(entry) if data is None else b'{"version":%s,"data":%s}' % (encode_json(entry["version"]), data)
			parts.append(encode_json(spec) + b":" + value)
		body = b"{%s}" % b",".join(encode_json(key) + b":" + (b"{%s}" % b",".join(parts) if key == "panels" else encode_json(value))
		                           for key, value in self.items())
		_check_size(len(body))
		return body


def _page_assets():
	"""Return the page version and source bytes. Unchanged file sizes and mtimes reuse the cached hash and sources."""
	global _PAGE_CACHE
	with _PAGE_CACHE_LOCK:
		stamp = snapshot_cache._file_sig(*_PAGE_FILES.values(), *shared.M.VERSION_PATHS)
		if stamp != _PAGE_CACHE[0] and (_PAGE_CACHE[0] is None or not shared.M.install_pending()):
			digest = hashlib.sha256(shared.M.kit_version().encode("utf-8"))
			files = {}
			for name, path in _PAGE_FILES.items():
				try:
					with open(path, "rb") as f:
						files[name] = f.read()
				except OSError:
					continue
				digest.update(name.encode("ascii") + hashlib.sha256(files[name]).digest())
			_PAGE_CACHE = stamp, digest.hexdigest(), files
		return _PAGE_CACHE[1:]


def _parse_id(raw, prefix):
	"""Positive integer id from "12" or "<prefix>12"; 400 otherwise."""
	text = str(raw or "").strip()
	if text[:1].upper() == prefix:
		text = text[1:]
	if not re.fullmatch(r"[1-9][0-9]{0,8}", text):
		raise ApiError(400, "bad_request", "invalid id " + str(raw))
	return int(text)


def _result(ok, payload, status=200):
	"""Turn a dashboard action result (ok, message-or-payload) into API data or an ApiError."""
	if isinstance(payload, dict):
		message = payload.get("message") or payload.get("error") or ""
		data = {k: v for k, v in payload.items() if k not in ("ok", "error")}
	else:
		message, data = str(payload or ""), {"message": str(payload or "")}
	if not ok:
		code = 409 if "changed" in message.lower() or "restarting" in message.lower() else 422
		raise ApiError(code, "conflict" if code == 409 else "unprocessable", message or "request rejected")
	return status, data


def _require_server(ctx, handler, body):
	"""Require this dashboard's Origin and a matching body.server_id for sensitive actions."""
	host = handler.headers.get("Host") or ""
	if (handler.headers.get("Origin") or "") != "http://" + host:
		raise ApiError(403, "forbidden", "this action requires the dashboard origin")
	if body.get("server_id") != ctx["server_id"]:
		raise ApiError(409, "conflict", "dashboard restarted; reload the page")
