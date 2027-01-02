"""The job queue for the page: GET /queue, GET /queue/log?job=N, POST /queue/action."""
import os
import re
import sqlite3
import time

from smk.base import reuse
from smk.dashboard import api_core
from smk.jobqueue import metrics
from smk.jobqueue import store
from smk.upkeep import disk_use


def get_queue(ctx, query):
	"""The queue; with samples of the machines also `use`, the object of GET /queue/metrics."""
	out = store.view()
	with reuse.on():
		out["work_disk"] = disk_use.panel()	# the last numbers; a scan runs beside the page
	if os.path.isfile(store.metrics_path()):
		try:
			out["use"] = get_metrics(ctx, query)
		except (OSError, sqlite3.Error):
			pass	# the curves never hide the queue
	return out


def get_metrics(ctx, query):
	span = (query.get("range") or ["1h"])[0]
	if span not in metrics.RANGES:
		raise api_core.ApiError(400, "bad_request", "range is 1h, 24h or 7d")
	if not os.path.isfile(store.metrics_path()):
		return {"range": span, "points": 0, "machines": []}
	now = time.time()
	day = time.localtime(now)
	samples = metrics.Store(store.metrics_path())
	try:
		return metrics.curves(samples, span, now, time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1)))
	finally:
		samples.close()


def page():
	"""The text of GET /metrics in the Prometheus format; None while the setting "machine": {"metrics": {"page": true}} is off."""
	if not metrics.limits(store.metrics_settings())["page"]:
		return None
	if not os.path.isfile(store.metrics_path()):
		return ""
	samples = metrics.Store(store.metrics_path())
	try:
		return metrics.prometheus(samples.last(time.time()))
	finally:
		samples.close()


def get_log(ctx, query):
	number = (query.get("job") or [""])[0]
	if not re.fullmatch(r"[0-9]{1,9}", number):
		raise api_core.ApiError(400, "bad_request", "job number expected")
	return {"job": int(number), "text": store.log_text(int(number))}


def post_action(ctx, body, handler=None):
	api_core._require_server(ctx, handler, body)
	name = body.get("action")
	if name not in ("cancel", "retry", "first", "pause_machine", "resume_machine", "pause", "resume", "move", "hold", "release", "give_up"):
		raise api_core.ApiError(400, "bad_request", "unknown action")
	try:
		return 200, {"message": store.action(name, body.get("job"), body.get("machine"), body.get("where"))}
	except ValueError as ex:
		raise api_core.ApiError(409, "conflict", str(ex))
	except OSError:
		raise api_core.ApiError(503, "busy", "The queue is busy. Try again shortly.")
