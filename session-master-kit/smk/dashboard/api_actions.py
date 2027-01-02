"""Dashboard REST API v2: handlers of POST, PATCH, PUT and DELETE."""
import math
import os
import re
import subprocess

from smk.base import bounds
from smk.base.errors import KitError
from smk.dashboard import actions_core
from smk.dashboard import actions_add
from smk.dashboard import actions_questions
from smk.dashboard import actions_tasks
from smk.dashboard import api_core
from smk.dashboard import api_panels
from smk.dashboard import api_reads
from smk.dashboard import command_apply
from smk.dashboard import hook_apply, hook_notice
from smk.dashboard import tool_notice
from smk.dashboard import backup_notice, compression_notice
from smk.dashboard import kit_update
from smk.dashboard import metrics_sqlite
from smk.dashboard import provider_limits
from smk.dashboard import question_search
from smk.dashboard import restart
from smk.dashboard import settings
from smk.dashboard import shared
from smk.base import trigger_words
from smk.session import script_runs
from smk.upkeep import perf


def _open_task_or_404(tid):
	"""Id of an open task; 404 when the task is not open."""
	task, is_open = api_reads._find_task(api_core._live_snapshot(), tid)
	if not is_open:
		raise api_core.ApiError(409, "conflict", "task T%s is not open" % task.get("id"))
	return task["id"]


def post_task(_ctx, body):
	"""Create a task (201)."""
	ok, data = actions_add._add_task(body.get("title"), description=body.get("description") or "", importance=body.get("importance") or "medium",
	                                 est=body.get("est") or "", category=body.get("category") or "", project=body.get("project"),
	                                 provider=body.get("provider") or "", model=body.get("model") or "",
	                                 only_provider=body.get("only_provider") or "", after=body.get("after", ""))
	if not ok and data.get("unknown"):	# the id stays without an answer, so the same save is not run again
		raise api_core.ApiError(503, "outcome_unknown", "Save outcome unknown. Check the latest items before sending again.")
	return api_core._result(ok, data, status=201)


def patch_task(_ctx, body, tid):
	"""Edit a never-started open task; body.version must be the task's edit_version."""
	n = _open_task_or_404(tid)
	if "version" not in body:
		raise api_core.ApiError(400, "bad_request", "version (the task's edit_version) is required")
	return api_core._result(*actions_tasks._edit_task(n, body.get("title"), body.get("description", ""), body))


def patch_task_bookmark(_ctx, body, tid):
	"""Set one task bookmark. The ledger answers for the task: the lists do not hold an archived one without a bookmark."""
	if set(body) != {"bookmarked"} or type(body["bookmarked"]) is not bool:
		raise api_core.ApiError(400, "bad_request", "Provide bookmarked as true or false")
	n = api_core._parse_id(tid, "T")
	if not shared.ledger.task_exists(n):
		raise api_core.ApiError(404, "not_found", "task T%d not found" % n)
	return api_core._result(*actions_questions._question_write("task-bookmark", n, bookmarked=body["bookmarked"]))


def post_task_action(_ctx, body, tid, action):
	"""Start, pause, resume, prioritize, approve, reopen, close or block a task."""
	if body and action in ("start", "pause", "resume", "prioritize", "reopen"):
		raise api_core.ApiError(400, "bad_request", action + " takes no body")
	if action == "reopen":
		task, is_open = api_reads._find_task(api_core._live_snapshot(), tid)
		if is_open:
			raise api_core.ApiError(409, "conflict", "task T%s is open" % task.get("id"))
		if task.get("archived"):
			raise api_core.ApiError(409, "conflict", "task T%s is archived" % task.get("id"))
		return api_core._result(*actions_tasks._reset_task(task["id"]))
	n = _open_task_or_404(tid)
	task = api_reads._find_task(api_core._live_snapshot(), tid)[0]
	if action not in api_panels._task_actions(task):
		why = "BLOCKED (%s)" % task["waits_for"] if task.get("waits_for") else "BLOCKED (%s)" % task["only_provider_blocked"] if action == "start" and task.get("only_provider_blocked") else str(task.get("state")).replace("_", " ")
		raise api_core.ApiError(409, "conflict", "T%s is %s: %s is not possible" % (n, why, action))
	if action == "start":
		return api_core._result(*actions_tasks._start_task(n))
	if action == "prioritize":
		return api_core._result(*actions_tasks._prioritize_task(n))
	if action in ("pause", "resume"):
		return api_core._result(*actions_tasks._pause_task(n, resume=action == "resume"))
	if action == "approve-close":
		if body:
			raise api_core.ApiError(400, "bad_request", "approval requires an empty body")
		outstanding = api_panels._outstanding_work(task)	# advisory: the approval stays a deliberate user decision
		ok, message = actions_tasks._close_task(n, outcome="done", result="Approved from dashboard")
		if ok and outstanding:
			message = "%s Closed with outstanding work: %s." % (message, "; ".join(outstanding))
		return api_core._result(ok, {"message": message, "outstanding": outstanding} if ok else message)
	if action == "block-on-question":
		if set(body) == {"question_id"}:
			qid = api_core._parse_id(body["question_id"], "Q")
			if not api_reads._find_question(qid)[1]:
				raise api_core.ApiError(409, "conflict", f"Q{qid} is no longer open")
			return api_core._result(*actions_tasks._block_task_on_question(n, qid=qid))
		if set(body) != {"title", "text"} or any(not isinstance(body[k], str) or not body[k].strip() for k in body):
			raise api_core.ApiError(400, "bad_request", "provide question_id or a question title and text")
		title, text = " ".join(body["title"].split()), body["text"].strip()
		if len(title) > bounds.QUESTION_TITLE_MAX or len(text) > bounds.TEXT_MAX:
			raise api_core.ApiError(400, "bad_request", "question title and text must be at most %d and %d characters" % (bounds.QUESTION_TITLE_MAX, bounds.TEXT_MAX))
		return api_core._result(*actions_tasks._block_task_on_question(n, title=title, text=text))
	if set(body) - {"outcome", "result"} or any(body.get(key) is not None and not isinstance(body[key], str) for key in ("outcome", "result")):
		raise api_core.ApiError(400, "bad_request", "provide outcome and result as strings")
	outcome = body.get("outcome") or "done"
	if outcome not in api_core.TASK_OUTCOMES:
		raise api_core.ApiError(400, "bad_request", "outcome must be one of " + ", ".join(api_core.TASK_OUTCOMES))
	return api_core._result(*actions_tasks._close_task(n, outcome=outcome, result=body.get("result") or ""))


def post_question(_ctx, body):
	"""Create an author question on the shared sequence."""
	if set(body) - {"text", "project", "topic", "bookmarked", "continuous", "allow_trigger"} or any(not isinstance(body[key], str) for key in {"project", "topic"} & body.keys()) \
	        or any(key in body and type(body[key]) is not bool for key in ("bookmarked", "continuous")):
		raise api_core.ApiError(400, "bad_request", "Provide text and an optional project, topic and bookmarked")
	_warn_trigger_words(body, "text")
	return api_core._result(*actions_questions._question_write("ask", text=body.get("text"), project=body.get("project"), topic=body.get("topic"),
	                                                          bookmark_new=body.get("bookmarked") is True), status=201)	# "continuous" of an older page is ignored


def post_question_script(ctx, body, qid, action_id, verb, handler=None):
	"""Start or stop a script button. The request names the question and the button only: no command, path or argument."""
	api_core._require_server(ctx, handler, body)
	if set(body) != {"server_id"}:
		raise api_core.ApiError(400, "bad_request", "expected only server_id")
	block, _ = api_reads._find_question(qid)
	n = shared.ledger.q_num(block)
	try:
		if verb == "start":
			script_runs.start(shared.ledger.ledger_events(False), n, action_id)
		else:
			script_runs.stop(n, action_id)
	except (KitError, OSError) as ex:
		raise api_core.ApiError(409, "conflict", str(ex)) from ex
	return 200, {"message": "Script started" if verb == "start" else "Stopping"}


def patch_question_bookmark(_ctx, body, qid):
	"""Set one bookmark independently of the displayed conversation revision."""
	if set(body) != {"bookmarked"} or type(body["bookmarked"]) is not bool:
		raise api_core.ApiError(400, "bad_request", "Provide bookmarked as true or false")
	block, _ = api_reads._find_question(qid)
	return api_core._result(*actions_questions._question_write("bookmark", shared.ledger.q_num(block), bookmarked=body["bookmarked"]))


def patch_question_read(_ctx, body, qid):
	"""Set a read receipt for the displayed conversation revision."""
	if set(body) != {"read", "revision"} or type(body["read"]) is not bool or type(body["revision"]) is not int:
		raise api_core.ApiError(400, "bad_request", "Provide read as true or false and the current revision")
	thread = {}
	block, _ = api_reads._find_question(qid, thread)
	if body["revision"] != thread["revision"]:
		raise api_core.ApiError(409, "conflict", "Question changed. Read the latest messages before marking it.")
	if thread["read"] is None:
		raise api_core.ApiError(409, "conflict", "A read receipt is unavailable for this question.")
	return api_core._result(*actions_questions._question_write("read", shared.ledger.q_num(block), revision=body["revision"], read=body["read"]))


def patch_question_title(ctx, body, qid, handler=None):
	"""Rename a question in any turn; the write is guarded by the displayed revision and the dashboard origin."""
	api_core._require_server(ctx, handler, body)
	title = body.get("title")
	if set(body) != {"server_id", "title", "revision"} or not isinstance(title, str) or type(body["revision"]) is not int:
		raise api_core.ApiError(400, "bad_request", "Provide a title, the current revision and server_id")
	title = title.strip()
	if not 1 <= len(title) <= shared.ledger.TITLE_MAX or any(not ch.isprintable() for ch in title):
		raise api_core.ApiError(400, "bad_request", f"A title needs 1 to {shared.ledger.TITLE_MAX} printable characters on one line")
	q = api_reads.get_question(None, None, qid)
	if not q["can_edit_title"]:
		raise api_core.ApiError(409, "conflict", "This question's title cannot be changed.")
	if body["revision"] != q["revision"]:
		raise api_core.ApiError(409, "conflict", "Question changed. Read the latest messages before renaming it.")
	return api_core._result(*actions_questions._question_write("title", q["id"], title, revision=body["revision"]))


def ledger_ready(q):
	"""Merging and splitting need the ledger and a question which is neither archived nor merged."""
	return q["can_set_project"]


TRIGGER_TEXT_FIELDS = {"answer": "answer", "followup": "text", "review": "note"}


def _warn_trigger_words(body, key):
	"""Refuse the author's text BODY[KEY] once when it holds a trigger word; the page sends it again with `allow_trigger`."""
	allowed = body.pop("allow_trigger", False)
	if type(allowed) is not bool:
		raise api_core.ApiError(400, "bad_request", "Provide allow_trigger as true or false")
	words = [] if allowed else trigger_words.found(shared.M.CONFIG, body.get(key))
	if words:
		raise api_core.ApiError(422, "trigger_words", "Wording which can trigger safeguards: %s. Send again to write it unchanged." % ", ".join(words))


def post_question_action(_ctx, body, qid, action):
	"""Check the visible turn here and again under the ledger lock in the writer."""
	if action in TRIGGER_TEXT_FIELDS:
		# A proposed or default choice is sent as answer text and checked against the offer by the writer.
		_warn_trigger_words(body, TRIGGER_TEXT_FIELDS[action])
	q = api_reads.get_question(None, None, qid)
	rev = body.get("revision", q["revision"])
	if type(rev) is not int or rev != q["revision"]:
		raise api_core.ApiError(409, "conflict", "Question changed. Read the latest messages before sending.")
	if q.get("merged_into"):
		raise api_core.ApiError(409, "conflict", f"Q{q['id']} was merged into Q{q['merged_into']}: write there.")
	if action in ("answer", "review") and "owner" in body:
		owner = body["owner"]
		link = {"prompt", "root", "owner", "revision", "other_revision"}
		fields = set(body) - link
		if (not link <= body.keys() or any(type(body[k]) is not int for k in ("owner", "root", "other_revision"))
		        or action == "answer" and (fields != {"answer", "chosen"} or body["chosen"] is not None and not isinstance(body["chosen"], str))
		        or action == "review" and not {"action"} <= fields <= {"action", "option", "note"}):
			raise api_core.ApiError(400, "bad_request", "Provide the prompt, owner, root and both revisions.")
		if q["id"] != body["root"] or owner not in q.get("merged", []):
			raise api_core.ApiError(409, "conflict", "Question membership changed.")
		source = api_reads.get_question(None, None, str(owner))
		if (not source.get("merge") or source.get("turn") != "author" or bool(source.get("approval")) != (action == "review")
		        or not source.get("prompt") or source["prompt"] != body["prompt"] or source["revision"] != body["other_revision"]):
			raise api_core.ApiError(409, "conflict", "Review the current merged question.")
		if action == "review":
			return api_core._result(*actions_questions._question_write("review", owner, revision=source["revision"],
			                        decision={k: body[k] for k in fields}, link=dict(root=q["id"], revision=rev, prompt=body["prompt"])))
		return api_core._result(*actions_questions._answer_question(owner, body["answer"], source["revision"], root=q["id"],
		                        root_revision=rev, prompt=body["prompt"], chosen=body["chosen"]))
	if action == "merge" and ledger_ready(q):
		if set(body) != {"other", "revision", "other_revision"} or any(type(body[k]) is not int or body[k] <= 0 for k in body):
			raise api_core.ApiError(400, "bad_request", "Provide the question to merge and the revisions of both")
		return api_core._result(*actions_questions._question_write("merge", body["other"], link={"open": q["id"], "revisions": [rev, body["other_revision"]]}))
	if action == "split" and ledger_ready(q):
		if set(body) - {"text", "title"} != {"revision"} or not isinstance(body.get("text"), str) or "title" in body and not isinstance(body["title"], str):
			raise api_core.ApiError(400, "bad_request", "Provide text, optionally a title, and the current revision")
		return api_core._result(*actions_questions._question_write("split", None, body["text"], revision=rev,
		                        link={"source": q["id"], "title": body.get("title")}))
	if action == "project" and q["can_set_project"]:
		if set(body) != {"project", "revision"} or not isinstance(body["project"], str):
			raise api_core.ApiError(400, "bad_request", "Provide a project and the current revision")
		return api_core._result(*actions_questions._question_write("set", q["id"], project=body["project"], revision=rev))
	if action == "topic" and q["can_set_project"]:
		if set(body) != {"topic", "revision"} or not isinstance(body["topic"], str):
			raise api_core.ApiError(400, "bad_request", "Provide a topic and the current revision")
		return api_core._result(*actions_questions._question_write("set", q["id"], revision=rev, topic=body["topic"]))
	if action == "export" and q["topic"]:
		if "revision" not in body or set(body) - {"revision", "auto"} or ("auto" in body and body["auto"] not in ("on", "off")):
			raise api_core.ApiError(400, "bad_request", "Provide the current revision and optionally auto as on or off")
		return api_core._result(*actions_questions._question_write("export", q["id"], revision=rev, auto=body.get("auto")))
	chat = q["chat"] or action == "followup" and not q["open"]	# an answered master question takes a follow-up
	if action == "followup" and chat and (set(body) - {"text", "revision"} or body.get("text") is not None and not isinstance(body["text"], str)):
		raise api_core.ApiError(400, "bad_request", "Provide text as a string and optionally the current revision")
	if chat:
		if action == "followup" and not set(body) - {"text", "revision"}:
			return api_core._result(*actions_questions._question_write(action, q["id"], body.get("text"), revision=rev))
	if action == "close" and not q["open"] and not set(body) - {"revision"}:
		return api_core._result(*actions_questions._question_write(action, q["id"], revision=rev))
	if q["open"]:
		if action == "review" and q["approval"]:
			if not {"action", "revision"} <= body.keys() or set(body) - {"action", "revision", "option", "note"}:
				raise api_core.ApiError(400, "bad_request", "Provide a review action and the current revision")
			return api_core._result(*actions_questions._question_write("review", q["id"], revision=rev,
			                                  decision={key: val for key, val in body.items() if key != "revision"}))
		if action == "answer" and not q["approval"]:
			if set(body) - {"answer", "revision", "chosen", "prompt"} or body.get("chosen") is not None and not isinstance(body["chosen"], str):
				raise api_core.ApiError(400, "bad_request", "Provide answer and optionally the current revision")
			if "prompt" in q and (body.get("prompt") != q["prompt"] or "revision" not in body):
				raise api_core.ApiError(409, "conflict", "Review the current prompt before sending.")
			return api_core._result(*actions_questions._answer_question(qid, body.get("answer"), rev, prompt=body.get("prompt"), chosen=body.get("chosen")))
		if action == "close":
			if set(body) - {"reason", "revision"} or body.get("reason") is not None and not isinstance(body["reason"], str):
				raise api_core.ApiError(400, "bad_request", "Provide an optional reason string and the current revision")
			return api_core._result(*actions_questions._close_question(qid, reason=body.get("reason") or "", revision=rev))
	raise api_core.ApiError(409, "conflict", "This action is unavailable for the current question.")


def patch_nudges(_ctx, body):
	"""Save the reminder list, complete or as the changes of single rows, under the general settings lock."""
	whole = {"rows"} <= set(body) <= {"rows", "max_seconds"}	# max_seconds: a reply of the GET sent back
	if not whole and not (body and set(body) <= {"changes", "deleted"}):
		raise api_core.ApiError(400, "bad_request", "Expected rows, or changes and deleted")
	ok, payload = settings._save_general_settings(nudge_rows=body.get("rows"), nudge_changes=None if whole else body)
	if not ok:
		raise api_core.ApiError(422, "unprocessable", payload["error"])
	from smk.base import bounds
	return 200, dict(payload, max_seconds=bounds.SECONDS_MAX)	# the same fields as the GET


def patch_settings(_ctx, body):
	"""Change provider settings; only the keys present in the body change."""
	unknown = sorted(set(body) - set(api_core.SETTINGS_KEYS))
	if unknown or not body:
		raise api_core.ApiError(400, "bad_request", "body needs one or more of " + ", ".join(api_core.SETTINGS_KEYS) + (" (unknown: " + ", ".join(unknown) + ")" if unknown else ""))
	ok, payload = settings._save_general_settings(**{k: body[k] for k in api_core.SETTINGS_KEYS if k in body})
	if not ok:
		raise api_core.ApiError(422, "unprocessable", payload["error"])
	status, data = api_core._result(ok, payload)
	return status, data.get("general_settings", data)


def put_quota(_ctx, body, provider):
	"""Record an observed remaining-quota figure for a provider."""
	_known_provider(provider)
	if set(body) - {"remaining_pct", "window", "resets_at", "note"} or any(body.get(key) is not None and not isinstance(body[key], str) for key in ("window", "resets_at", "note")):
		raise api_core.ApiError(400, "bad_request", "Provide remaining_pct and optional window, resets_at and note (strings)")
	pct = body.get("remaining_pct")
	try:
		finite = type(pct) is not bool and (pct is None or math.isfinite(float(pct)))
	except (TypeError, ValueError, OverflowError):
		finite = True	# other non-numbers get the writer's own message
	if not finite:
		raise api_core.ApiError(422, "unprocessable", "remaining_pct must be a number between 0 and 100")
	window = body.get("window") or "weekly"
	if window.strip().lower() not in ("5h", "daily", "weekly", "monthly", "rolling", "custom"):
		raise api_core.ApiError(422, "unprocessable", "window must be one of " + ", ".join(api_core.QUOTA_WINDOWS))
	return api_core._result(*settings._update_provider_quota(provider, remaining_pct=body.get("remaining_pct"), window=window,
	                                         resets_at=body.get("resets_at") or "", note=body.get("note") or ""))


def delete_quota(_ctx, _body, provider):
	"""Remove the recorded quota override of a provider."""
	_known_provider(provider)
	return api_core._result(*settings._update_provider_quota(provider, clear=True))


def post_context_limits(_ctx, body, provider):
	"""Set the context limits of a provider; body {"limits": {"master" | "agent" | "research" | "review": tokens | "recommended" | "max" | null}}."""
	_known_provider(provider)
	return api_core._result(*provider_limits._save_role_limits(provider, body.get("limits")))


def post_context_limits_seen(_ctx, _body, provider):
	"""Mark the limit recommendations of PROVIDER as shown (its rules dialog was opened); no limit changes."""
	_known_provider(provider)
	return api_core._result(*provider_limits._mark_limits_seen(provider))


def _known_provider(provider):
	"""404 unless PROVIDER is registered."""
	if provider not in api_core.registered_providers():
		raise api_core.ApiError(404, "not_found", "unknown provider " + provider)


def post_note_comment(ctx, body, note_id, handler=None):
	"""Comment on a self-improvement note (needs server_id and the current master fence)."""
	api_core._require_server(ctx, handler, body)
	text = body.get("text")
	if not re.fullmatch(r"MI-\d+", note_id) or not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
		raise api_core.ApiError(400, "bad_request", "a note id MI-<n> and a comment of 1-4000 characters are required")
	env, lock = actions_core._master_env()
	if not lock or not lock.get("fence_token") or body.get("fence") != lock["fence_token"]:
		raise api_core.ApiError(409, "conflict", "master changed; reload before commenting")
	try:
		result = subprocess.run(ctx["command"][:2] + [os.path.join(shared.KIT_DIR, "master.py"), "improvements", "comment", note_id, "--text=" + text],
		                        cwd=shared.M.PROJECT, env=env, capture_output=True, timeout=20)
	except (OSError, subprocess.SubprocessError):
		raise api_core.ApiError(503, "unavailable", "could not run the comment command; check the improvement ledger")
	if result.returncode:
		raise api_core.ApiError(409, "conflict", "cannot save; check the master lock, note id and master_notes plugin")
	return 201, {"note_id": note_id}


def post_perf(ctx, body, handler=None):
	"""One bundle of measurements of a page for the speed log; anything the page does not send refuses the whole bundle."""
	api_core._require_server(ctx, handler, body)
	try:
		if perf.LOG:
			perf.LOG.bundle({k: v for k, v in body.items() if k != "server_id"})
	except (ValueError, TypeError, OverflowError):
		raise api_core.ApiError(400, "bad_request", "invalid measurement bundle")
	return 200, {}


def post_server_action(ctx, body, action, handler=None):
	"""restart | shutdown the dashboard server (202)."""
	api_core._require_server(ctx, handler, body)
	if action == "shutdown":
		ctx["after"] = "shutdown"
		return 202, {"action": "shutdown"}
	if shared.M.install_pending():
		raise api_core.ApiError(409, "conflict", "a kit install is running or was interrupted; the current server keeps running")
	try:
		restart._check_restart(ctx["command"])
	except subprocess.TimeoutExpired as ex:
		raise api_core.ApiError(503, "unavailable", "dashboard startup check " + shared.PC.subprocess_error(ex) + "; the current server keeps running")
	except (OSError, subprocess.SubprocessError):
		raise api_core.ApiError(503, "unavailable", "the new dashboard failed its startup check; the current server keeps running")
	ctx["after"] = "restart"
	return 202, {"action": "restart"}


def post_rebuild_embeddings(ctx, body, handler=None):
	"""Queue one fresh pass over docs and Questions on the local embedding worker."""
	from smk.dashboard import embedding_queue
	api_core._require_server(ctx, handler, body)
	if set(body) != {"server_id"}:
		raise api_core.ApiError(400, "bad_request", "Expected only server_id.")
	key, _, _ = question_search.embedding_plan(rebuild=True)
	if not key:
		raise api_core.ApiError(503, "unavailable", "Enable Ollama and select a local embedding model in Providers.")
	if not embedding_queue.request_rebuild(key):
		raise api_core.ApiError(409, "busy", "The embedding worker is unavailable or already rebuilding.")
	return 202, {"message": "Queued an embedding rebuild for docs and Questions."}


def post_consolidation_check(ctx, body, handler=None):
	"""Run one local review without changing the daily schedule or editing documents."""
	api_core._require_server(ctx, handler, body)
	if set(body) != {"server_id"}:
		raise api_core.ApiError(400, "bad_request", "Expected only server_id.")
	from smk.upkeep import doc_consolidate
	try:
		report = doc_consolidate.run_now(shared.M)
	except OSError:
		raise api_core.ApiError(503, "unavailable", "Could not send or record consolidation suggestions.")
	status = report["status"]
	if status not in ("ok", "partial"):
		raise api_core.ApiError(503, "unavailable", report.get("reason") or "Could not send consolidation suggestions.")
	sent = report["sent"]
	message = "No new consolidation matches."
	if sent:
		message = f"Sent {sent} consolidation suggestion{'s' if sent != 1 else ''} to the master inbox."
	if status == "partial":
		message += f" Checked {report['embedded']} of {report['sections']} sections."
	return 200, {"status": status, "sent": sent, "message": message}


def post_context_advice(ctx, body, handler=None):
	"""Ask the current master to explain the provider's recommendations in the console."""
	api_core._require_server(ctx, handler, body)
	fence = body.get("fence_token")
	if set(body) != {"server_id", "fence_token"} or type(fence) is not int or fence <= 0:
		raise api_core.ApiError(400, "bad_request", "Expected server_id and a positive integer fence_token.")
	lock, advice = api_panels._session_optimization(fence)
	if not advice:
		raise api_core.ApiError(409, "conflict", "Master or settings changed. Refresh the Context window.")
	try:
		number = shared.M.post("dashboard", advice["message"], to=lock["name"], quiet=True, owner=lock)
	except KitError:
		raise api_core.ApiError(409, "conflict", "Could not verify the master or inbox. Refresh the Context window.")
	except OSError:
		raise api_core.ApiError(503, "unavailable", "Could not send the request to the master inbox.")
	return 201, {"inbox_post": number, "message": f"Explanation requested in the master inbox (#{number}). No settings changed."}


def _hook_fix(ctx, body, handler, keys, run):
	"""Common checks of the two hook requests; only a host name and the preview token come from the page."""
	api_core._require_server(ctx, handler, body)
	if set(body) != keys or not all(isinstance(body[k], str) for k in keys):
		raise api_core.ApiError(400, "bad_request", "expected only " + ", ".join(sorted(keys)))
	try:
		return 200, run(api_core._live_snapshot().get("master"))
	except hook_apply.Refused as ex:
		raise api_core.ApiError(409, "conflict", str(ex)) from ex


def post_hooks_preview(ctx, body, handler=None):
	"""What the Apply button of a "hooks missing" warning would add."""
	return _hook_fix(ctx, body, handler, {"server_id", "host"}, lambda master: hook_apply.preview(master, body["host"]))


def post_hooks_apply(ctx, body, handler=None):
	"""Add the previewed hooks."""
	return _hook_fix(ctx, body, handler, {"server_id", "host", "token"}, lambda master: hook_apply.apply(master, body["host"], body["token"]))


def _tool_fix(ctx, body, handler, keys, run):
	"""Common checks of the two tool requests; only a tool name and the preview token come from the page."""
	api_core._require_server(ctx, handler, body)
	if set(body) != keys or not all(isinstance(body[k], str) for k in keys):
		raise api_core.ApiError(400, "bad_request", "expected only " + ", ".join(sorted(keys)))
	try:
		return 200, run()
	except tool_notice.Refused as ex:
		raise api_core.ApiError(409, "conflict", str(ex)) from ex


def _fix_of(name):
	"""The module whose fixed list holds NAME; a name in neither list is refused by the tool hints."""
	if name in (backup_notice.NAME, compression_notice.NAME):
		return backup_notice
	return command_apply if name in command_apply.COMMANDS else tool_notice


def post_tools_preview(ctx, body, handler=None):
	"""The command the Apply button of a tool hint would run."""
	return _tool_fix(ctx, body, handler, {"server_id", "tool"}, lambda: _fix_of(body["tool"]).preview(body["tool"]))


def post_tools_apply(ctx, body, handler=None):
	"""Start the previewed install."""
	return _tool_fix(ctx, body, handler, {"server_id", "tool", "token"}, lambda: _fix_of(body["tool"]).apply(body["tool"], body["token"]))


def post_warning_ignore(ctx, body, action, handler=None):
	"""Update one of the two existing ignore lists by name, without running an Apply command."""
	api_core._require_server(ctx, handler, body)
	fields = set(body) - {"server_id"}
	if len(fields) != 1 or not fields <= set(settings.WARNING_SETTINGS):
		raise api_core.ApiError(400, "bad_request", "Expected one warning settings block.")
	field = fields.pop()
	block = body[field]
	names = block.get("ignore") if isinstance(block, dict) and set(block) == {"ignore"} else None
	if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
		raise api_core.ApiError(400, "bad_request", "Expected a non-empty list of warning names.")
	ignore = action == "ignore"
	if ignore:
		known = hook_notice.ignorable if field == "hook_warnings" else (set(tool_notice.TOOLS) | {backup_notice.NAME, compression_notice.NAME}).__contains__
		if not all(map(known, names)):
			raise api_core.ApiError(400, "bad_request", "Unknown warning name.")
	settings._save_warning_ignore(field, list(dict.fromkeys(names)), ignore)
	return 200, settings.warning_ignores()


def post_search_setup(ctx, body, handler=None):
	"""Send a local semantic search setup request to the master inbox."""
	api_core._require_server(ctx, handler, body)
	saved = settings._read_general_settings(search_only=True)
	search = question_search.status(saved)
	if not search["needs_setup"]:
		raise api_core.ApiError(409, "conflict", "Search setup status changed. Refresh the SQLite panel.")
	flags = question_search.switches(saved)
	sources = " and ".join(label for key, label in (("semantic_questions", "Questions"), ("semantic_docs", "docs")) if flags[key])
	text = (f"Please set up semantic search for {sources}. " + search["note"]
	        + " Install and start local Ollama and configure a local embedding model as needed. Verify semantic search.")
	try:
		number = shared.M.post("dashboard", text, quiet=True)
	except OSError:
		raise api_core.ApiError(503, "unavailable", "Could not send the request to the master inbox.")
	return 201, {"inbox_post": number, "message": f"Installation request sent to the master inbox (#{number})."}


def post_skip_smk(ctx, body, handler=None):
	"""Ask the master to make the editors skip .smk; no editor setting is changed here."""
	api_core._require_server(ctx, handler, body)
	text = backup_notice.skip_request()
	if not text:
		raise api_core.ApiError(409, "conflict", "No editor misses .smk now. Refresh the Context window.")
	try:
		number = shared.M.post("dashboard", text, quiet=True)
	except (KitError, OSError):
		raise api_core.ApiError(503, "unavailable", "Could not send the request to the master inbox.")
	return 201, {"inbox_post": number, "message": f"Request sent to the master inbox (#{number}). No settings changed."}


def post_sqlite_leftovers(ctx, body, handler=None):
	"""Ask the master, once until the post is handled, to resolve the databases marked as leftover. Nothing is deleted here."""
	api_core._require_server(ctx, handler, body)
	try:
		sent = api_panels.leftover_request(strict=True)
	except (shared.PC.state_files().LockTimeout, KitError, OSError):
		raise api_core.ApiError(503, "unavailable", "Could not read the master inbox. Try again.")
	if sent:
		raise api_core.ApiError(409, "conflict", f"The master was asked already (inbox #{sent}).")
	found = [db for db in metrics_sqlite._collect_sqlite_stats().get("dbs") or [] if db.get("leftover") is True]
	if not found:
		raise api_core.ApiError(409, "conflict", "No leftover database now. Refresh the SQLite panel.")
	rows = "\n".join(f"- {db['path']} ({db['total_bytes']} bytes)" for db in found)
	text = (f"{api_panels.LEFTOVER_REQUEST} The kit does not use these files. Check who made each one, then remove or move it, "
	        f"and mark this post handled.\n{rows}")
	try:
		number = shared.M.post("dashboard", text, quiet=True)
	except OSError:
		raise api_core.ApiError(503, "unavailable", "Could not send the request to the master inbox.")
	return 201, {"inbox_post": number, "message": f"Request sent to the master inbox (#{number}). No file was changed."}


def post_kit_upgrade(ctx, body, handler=None):
	"""Queue a kit upgrade task."""
	api_core._require_server(ctx, handler, body)
	ok, payload = kit_update._queue_kit_upgrade()
	if not ok:
		raise api_core.ApiError(409, "conflict", payload.get("error") or payload.get("message") or "upgrade not queued")
	return 200, {k: v for k, v in payload.items() if k != "ok"}
