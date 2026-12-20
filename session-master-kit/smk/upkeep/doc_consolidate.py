"""Suggest overlapping documentation to the master once per local day while the task loop runs."""
import datetime
import json
import os
from pathlib import Path
import sys
import threading

_tick = None


def _active(api):
	"""Return the active task loop's lease token. Maintenance ticks can also run during a pause."""
	master = sys.modules["__main__"]
	progress = sys.modules.get("session_master_plugin_task_progress")
	if not progress or not api.config().get("enabled", True) or master.install_pending():
		return None
	directory = Path(api.state_dir, "plugins", "task_progress")
	owner = master.read_lock()
	record = progress._read_json(directory / "task-loop.pid.json")
	lease = progress._read_json(directory / "task-loop.lease")
	if (not all(isinstance(r, dict) for r in (owner, record, lease)) or owner.get("unreadable")
	        or not owner.get("fence_token") or owner["fence_token"] != record.get("fence_token")
	        or record.get("pid") != os.getpid() or lease.get("pid") != os.getpid()
	        or not record.get("lstart") or lease.get("lstart") != record["lstart"]
	        or progress._pause_state(directory / progress.PAUSE_FILE, owner) is not False):
		return None
	settings = master.P.saved_settings(api.state_dir, master.CONFIG)
	if (settings.get("suggest_doc_consolidations", True) is True and
	        master.P.context_limits(owner["provider"], master.CONFIG, settings)["task_loop_enabled"]):
		return lease.get("token")
	return None


def _scan(api):
	"""Only the read-only scan runs in the worker. The plugin host handles timeout and command logging."""
	args = [sys.executable, "-IB", os.path.join(api.kit_dir, "smk", "search", "doc_consolidate.py"), "--json"]
	if not sys.modules["__main__"].PC.is_windows():
		args[:0] = ["nice", "-n", "20"]
	result = api.run(args, timeout=30, cwd=api.project_dir)
	if not result["ok"]:
		return {"status": "failed"}
	try:
		output = Path(result["stdout_path"]).read_text(encoding="utf-8") if result.get("stdout_path") else result["stdout"]
		data = json.loads(output)
		if isinstance(data, dict) and data.get("status") in ("ok", "unavailable"):
			return data
	except (OSError, ValueError):
		pass
	return {"status": "failed"}


def _deliver(post, state, report, day):
	"""Send a single digest of new groups. Only a successful post consumes the IDs."""
	seen = set(state.get("seen", []))
	fresh = {}
	if report["status"] == "ok":
		items = report.get("suggestions", [])
		if not isinstance(items, list):
			return {"date": day, "status": "failed", "seen": sorted(seen)}
		for item in items:
			if not isinstance(item, dict):
				continue
			key, text = item.get("id"), item.get("summary") or item.get("text")
			if isinstance(key, str) and key and key not in seen and isinstance(text, str) and text.strip():
				fresh[key] = " ".join(text.split())
				if len(fresh) == 5:
					break
	status = report["status"]
	embedded, total = report.get("embedded", 0), report.get("sections", 0)
	if status == "ok" and embedded < total:
		status = "partial"
	if fresh:
		message = ("Review these documentation groups. Consolidate only verified duplicates. "
		           "Keep every distinct fact, example and exception. Flag conflicts for review. "
		           "Exclude a false positive with master.py doc-exclude docs/a.md docs/b.md. "
		           'No automatic edits. Record completed edits only with t-done N "RESULT" --kept docs/guide.md --consolidated docs/source.md (repeat --consolidated per source).')
		if status == "partial":
			message += f" Partial scan ({embedded}/{total} sections)."
		message += "\n- " + "\n- ".join(fresh.values())
		if post(message) is not None:
			seen.update(fresh)
		else:
			status = "post_failed"
	return {"date": day, "status": status, "seen": sorted(seen), "embedded": embedded, "sections": total}


def run_now(master):
	"""Check the local project once, sharing delivery and seen IDs with the daily worker."""
	from smk.search.doc_consolidate import scan
	report = scan(master.PROJECT, master.CONFIG, master.STATE)
	if report["status"] != "ok":
		return report

	def publish(state):
		"""Recheck seen IDs under the delivery lock without changing the daily receipt."""
		receipt = _deliver(lambda text: master.post("dashboard", text, quiet=True), state, report, None)
		report["status"] = receipt["status"]
		report["sent"] = len(receipt["seen"]) - len(state.get("seen", []))
		if report["sent"]:
			return dict(state, seen=receipt["seen"])

	master.locked_json_update(os.path.join(master.STATE, "doc-consolidate.json"), publish)
	return report


def _scheduler(api):
	"""Start one bounded scan, then publish on the next active tick under the same lease."""
	worker = None
	completed = None
	results = []

	def tick(event):
		"""Start or collect today's scan only while this loop holds the active lease."""
		nonlocal worker, completed
		day = datetime.date.fromtimestamp(event["now"]).isoformat()
		if completed == day or (worker is not None and worker.is_alive()):
			return
		lease = _active(api)
		if not lease:
			return
		master = sys.modules["__main__"]
		path = os.path.join(api.state_dir, "doc-consolidate.json")
		state = master._read_state_json(path, dict)
		if state.get("date") == day:
			completed = day
			return
		if results:
			scan_day, token, report = results.pop()
			if (scan_day, token) == (day, lease):
				# api.post redirects process output. Call it on the loop thread, never the scan thread.
				receipt = master.locked_json_update(path, lambda current: _deliver(api.post, current, report, day))
				completed = day
				api.log("daily docs review", day, receipt["status"])
				return

		def scan():
			"""Return a dated scan report to the loop thread, including failures."""
			try:
				report = _scan(api)
			except Exception as err:
				api.log("daily docs review failed", type(err).__name__)
				report = {"status": "failed"}
			results.append((day, lease, report))

		worker = threading.Thread(target=scan, name="docs-review", daemon=True)
		worker.start()

	return tick


def loop_step(now):
	"""Reuse the registered task loop's API without requiring a project plugin upgrade."""
	global _tick
	if _tick is None:
		from smk.base import signals
		api = signals.task_progress_api()
		if api is None:
			return
		_tick = _scheduler(api)
	try:
		_tick({"now": now})
	except Exception as exc:
		# Keep failures isolated from scheduled backups and other maintenance.
		print("Daily docs review skipped (%s)" % type(exc).__name__, file=sys.stderr)
