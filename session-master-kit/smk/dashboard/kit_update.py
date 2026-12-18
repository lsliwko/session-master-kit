"""Version check of the kit and the upgrade task."""
import re
import threading
import time

from smk.dashboard import actions_add
from smk.dashboard import render
from smk.dashboard import shared


_KIT_VERSION_CACHE = {}
_KIT_VERSION_LOCK = threading.Lock()
_UPGRADE_TITLE = "Upgrade local Session Master Kit"
_KIT_FETCH_ERROR = [None]


def _fetch_kit_version():
	"""Fetch only the fixed public version file. No redirects, account or project data."""
	import http.client
	from urllib.parse import urlsplit
	_KIT_FETCH_ERROR[0] = None
	conn = None
	try:
		conn = http.client.HTTPSConnection("raw.githubusercontent.com", timeout=4, context=shared.PC.ssl_context())
		conn.request("GET", urlsplit(render.REPOSITORY_URL).path + "/main/VERSION")
		response = conn.getresponse()
		if response.status == 200:
			raw = response.read(65)
			if len(raw) <= 64:
				return raw.decode("ascii").strip()
		_KIT_FETCH_ERROR[0] = f"HTTP {response.status}"
	except (OSError, UnicodeError, http.client.HTTPException) as ex:
		_KIT_FETCH_ERROR[0] = f"{type(ex).__name__}: {ex}"[:200]
	finally:
		if conn is not None:
			conn.close()
	return None


def _kit_update():
	"""Only the live dashboard requests metadata. Cache failures briefly and compare numeric versions."""
	def version(value):
		"""Parse `MAJOR.MINOR.PATCH` into a tuple of ints; None for any other text."""
		if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", value):
			return tuple(map(int, value.split(".")))
	with _KIT_VERSION_LOCK:
		if time.monotonic() >= _KIT_VERSION_CACHE.get("expires", 0):
			latest = _fetch_kit_version()
			ttl = 3600 if version(latest) else 60
			_KIT_VERSION_CACHE.update(latest=latest, expires=time.monotonic() + ttl)
		latest = _KIT_VERSION_CACHE["latest"]
	installed = shared.M.kit_version()
	current, target = version(installed), version(latest)
	available = bool(current and target and target > current)
	tid = None
	if available:
		_, pending, _ = shared.ledger.t_load()
		tid = next((shared.ledger.t_num(b) for b in pending if shared.ledger.q_title(b) == _UPGRADE_TITLE), None)
	return {"installed": installed, "latest": latest if target else None, "available": available, "task_id": tid,
	        "error": None if target else _KIT_FETCH_ERROR[0] or "unparseable version"}


def _queue_kit_upgrade():
	"""Called under the dashboard write lock. Recheck version and pending work on every click."""
	info = _kit_update()
	if not info["available"]:
		return False, {"error": "No newer kit version is verified. Refresh the dashboard."}
	if info["task_id"]:
		return True, {"task_id": info["task_id"]}
	return actions_add._add_task(_UPGRADE_TITLE, f"Upgrade this project's local Session Master Kit from {info['installed']} to {info['latest']}. "
	                 "Preserve project settings, plugins and local changes. Verify the upgrade.", project=shared.ledger.task_project())
