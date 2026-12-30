"""What the buttons do for questions and agent messages."""
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager

from smk.ledger import access
from smk.dashboard import actions_core
from smk.dashboard import shared


def _agent_message_write(job, body):
	"""Run the protected writer with the displayed run and message passed as JSON on stdin."""
	env, _ = actions_core._master_env(allow_offline=True)
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"from smk.cli import command_errors\n"
		"with command_errors():\n"
		"    from smk.base.binding import for_master\n"
		"    job, body = json.load(sys.stdin)\n"
		"    from smk.agents import agent_messages\n"
		"    print(json.dumps(for_master(agent_messages, master._submod).send(job, **body)))\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, shared.KIT_DIR], cwd=shared.M.PROJECT, env=env, capture_output=True,
		                      input=json.dumps([job, body]), timeout=20, **shared.PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Check message history before retrying: {shared.PC.subprocess_error(ex)}"
	if proc.returncode:
		return False, (proc.stderr or proc.stdout).strip()
	return True, json.loads(proc.stdout.splitlines()[-1])


@contextmanager
def _question_writer(ticket, *, auto_export=False):
	"""In the one-shot child, bound individual lock waits and flush a private receipt before views and inbox."""
	from smk.session import locking
	from smk.base import platform_compat as PC
	from smk.base.errors import KitError
	from smk.base.flat import submod
	locking.LOCK_WAIT = 5.0 if auto_export else 2.0
	access.current(submod)
	from smk.ledger import append
	append.question_published.set(lambda n: print(f"\n{ticket}:{n}", file=sys.stderr, flush=True))
	try:
		yield
	except (PC.state_files().LockTimeout, KitError) as ex:
		# Ownership checks and exports can wrap a lock timeout in a command error.
		if not any(isinstance(e, PC.state_files().LockTimeout) for e in (ex, ex.__context__)):
			raise
		raise KitError(f"\n{ticket}:busy") from ex


def _question_write(action, n=None, text="", project=None, revision=None, topic=None, decision=None, bookmarked=None, read=None, auto=None, bookmark_new=False, link=None):
	"""Send data on stdin to the guarded ledger writer in the same environment as other dashboard actions."""
	from smk.dashboard import api_core
	env, _ = actions_core._master_env()
	ticket = os.urandom(16).hex()
	payload = [ticket, action, n, text, project, revision]
	if topic is not None or decision is not None or bookmarked is not None or read is not None or auto is not None or bookmark_new or link:
		payload.append({"topic": topic, "decision": decision, "bookmarked": bookmarked, "read": read, "auto": auto, "bookmark_new": bookmark_new, **(link or {})})
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"from smk.cli import command_errors\n"
		"from smk.dashboard.actions_questions import _question_writer\n"
		"ticket, action, n, text, project, revision, *extra = json.load(sys.stdin)\n"
		"options = extra[0] if extra else {}\n"
		"with command_errors(), _question_writer(ticket, auto_export=action == 'export' and options.get('auto') is not None):\n"
		"    from smk.base.binding import for_master\n"
		"    from smk.ledger import api as ledger\n"
		"    if action == 'answer': ledger.q_answer(n, text, revision=revision, dashboard=True, prompt=options.get('prompt'), chosen=options.get('chosen'), root=options.get('root'), root_revision=options.get('revision'))\n"
		"    elif action == 'close-prompt': ledger.q_answer(n, text, revision=revision, track=False, closure='author')\n"
		"    elif action == 'review':\n"
		"        ledger.q_review(n, revision=revision, dashboard=True, root=options.get('root'), root_revision=options.get('revision'), prompt=options.get('prompt'), **options['decision'])\n"
		"    elif action == 'bookmark':\n"
		"        ledger.set_question_bookmark(n, options['bookmarked'])\n"
		"        print(json.dumps({'question_id': n, 'bookmarked': options['bookmarked']}))\n"
		"    elif action == 'task-bookmark':\n"
		"        ledger.set_task_bookmark(n, options['bookmarked'])\n"
		"        print(json.dumps({'task_id': n, 'bookmarked': options['bookmarked']}))\n"
		"    elif action == 'title':\n"
		"        ledger.set_question_title(n, text, revision)\n"
		"        print(json.dumps({'question_id': n}))\n"
		"    elif action == 'read':\n"
		"        ledger.set_question_read(n, options['read'], revision)\n"
		"        print(json.dumps({'question_id': n, 'read': options['read']}))\n"
		"    elif action == 'merge': ledger.q_merge(options['open'], n, {options['open']: options['revisions'][0], n: options['revisions'][1]}, dashboard=True)\n"
		"    elif action == 'split': ledger.q_split(options['source'], text, options['title'], revision, author=True)\n"
		"    elif action == 'export':\n"
		"        from smk.ledger import question_topics\n"
		"        topics, auto = for_master(question_topics, master._submod), options.get('auto')\n"
		"        try: print(json.dumps(topics.export(n, revision) if auto is None else topics.set_auto(n, auto == 'on', revision)))\n"
		"        except OSError as ex: raise master.KitError('Could not export decisions: ' + str(ex))\n"
		"    else: print(json.dumps({'question_id': ledger.chat_write(action, n, text, project, revision, options.get('topic'), bookmark=bool(options.get('bookmark_new')))}))\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, shared.KIT_DIR], cwd=shared.M.PROJECT, env=env, capture_output=True,
		                      input=json.dumps(payload), timeout=20, **shared.PC.text_kwargs())
	except subprocess.TimeoutExpired as ex:
		proc = ex
	except OSError as ex:
		return False, f"Could not start question writer: {shared.PC.subprocess_error(ex)}"
	err = proc.stderr or ""
	if isinstance(err, bytes):  # TimeoutExpired may carry bytes even in text mode.
		err = err.decode("utf-8", "replace")
	# A stopped child can lose its reply on either side of the atomic replace.
	interrupted = isinstance(proc, subprocess.TimeoutExpired) or proc.returncode < 0 or not (err if proc.returncode else proc.stdout or "").strip()
	expected = n if n is not None else r"[1-9][0-9]*"
	receipt = re.search(rf"(?m)^{ticket}:({expected})\r?\n", err)
	if receipt:
		n = int(receipt[1])
		if action == "task-bookmark" and (interrupted or proc.returncode):
			return True, {"task_id": n, "bookmarked": bookmarked, "message": f"T{n} saved. View refresh or notification may be incomplete. Do not resend."}
		if interrupted or proc.returncode:
			data = {"question_id": n, "message": f"Q{n} saved. View refresh or notification may be incomplete. Do not resend."}
			if action == "read":
				data["read"] = read
			if action == "bookmark":
				data["bookmarked"] = bookmarked
			return True, data
		if f"Q{n} saved. Inbox unavailable:" in err:
			return True, {"question_id": n, "message": f"Q{n} saved. Inbox notification unavailable. Do not resend."}
	item = "" if n is None else ("T%d" if action == "task-bookmark" else "Q%d") % n
	# Only exports can succeed without publishing a question to the ledger.
	if interrupted or (action != "export" and not proc.returncode and not receipt):
		raise api_core.ApiError(503, "unavailable", f"Save outcome unknown. Check {item or 'the latest questions'} before sending again.")
	if f"{ticket}:busy" in err.splitlines():
		raise api_core.ApiError(503, "busy", f"{item or 'Question'} not saved. The writer is busy. Try again shortly.")
	if proc.returncode:
		return False, (proc.stderr or proc.stdout).strip()
	if action == "close-prompt":
		return True, {"question_id": n, "message": f"Q{n} closed."}
	if action in ("answer", "review"):
		return True, {"question_id": n, "message": proc.stdout.strip()}
	if action in ("merge", "split"):
		return True, {"question_id": n, "message": f"Q{n} saved" if action == "split" else f"Q{n} merged"}
	if action in ("export", "bookmark", "task-bookmark", "read"):
		return True, json.loads(proc.stdout.splitlines()[-1])
	return True, {"question_id": n, "message": f"Q{n} saved"}


def _answer_question(qid, answer, revision=None, *, close=False, prompt=None, chosen=None, root=None, root_revision=None):
	"""Validate an author answer and use the same locked write as q-answer."""
	try:
		n = int(str(qid).lstrip("Qq"))
	except (TypeError, ValueError):
		return False, "invalid question id"
	if n <= 0:
		return False, "question id must be positive"
	text = answer if isinstance(answer, str) else ""
	if not text.strip():
		return False, "answer cannot be empty"
	if len(text.encode("utf-16-le")) > 8000 or "\0" in text:
		return False, "answer exceeds 4000 chars"
	return _question_write("close-prompt" if close else "answer", n, text, revision=revision, link=dict(prompt=prompt, chosen=chosen, root=root, revision=root_revision) if prompt else None)


def _close_question(qid, reason="", revision=None):
	"""Close open question Q<qid> via master.py q-answer and notify master inbox."""
	clean_reason = re.sub(r"\s+", " ", str(reason or "")).strip() or "Closed from dashboard"
	ok, msg = _answer_question(qid, clean_reason, revision, close=True)
	if not ok:
		return False, msg
	try:
		n = int(str(qid).lstrip("Qq"))
		env, _lock = actions_core._master_env()
		subprocess.run(
			[sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py"), "post", "--from", "dashboard", *actions_core._post_project("q", n), f"Question Q{n} closed from dashboard: {clean_reason[:200]}"],
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15, check=True,
		)
	except Exception:
		return True, f"Q{msg['question_id']} closed. Inbox notification unconfirmed. Do not resend."
	return True, msg["message"]
