"""The job queue for the page: GET /queue, GET /queue/log?job=N, POST /queue/action."""
import re

from smk.dashboard import api_core
from smk.jobqueue import store


def get_queue(ctx, query):
	return store.view()


def get_log(ctx, query):
	number = (query.get("job") or [""])[0]
	if not re.fullmatch(r"[0-9]{1,9}", number):
		raise api_core.ApiError(400, "bad_request", "job number expected")
	return {"job": int(number), "text": store.log_text(int(number))}


def post_action(ctx, body, handler=None):
	api_core._require_server(ctx, handler, body)
	name = body.get("action")
	if name not in ("cancel", "retry", "first", "pause_machine", "resume_machine", "pause", "resume", "move", "hold", "release"):
		raise api_core.ApiError(400, "bad_request", "unknown action")
	try:
		return 200, {"message": store.action(name, body.get("job"), body.get("machine"), body.get("where"))}
	except ValueError as ex:
		raise api_core.ApiError(409, "conflict", str(ex))
	except OSError:
		raise api_core.ApiError(503, "busy", "The queue is busy. Try again shortly.")
