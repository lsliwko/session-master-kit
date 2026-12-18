"""What the buttons do for questions and agent messages."""
import json
import os
import re
import subprocess
import sys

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
		"    from smk.base.flat import submod\n"
		"    job, body = json.load(sys.stdin)\n"
		"    print(json.dumps(submod('agent_messages').send(job, **body)))\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, shared.KIT_DIR], cwd=shared.M.PROJECT, env=env, capture_output=True,
		                      input=json.dumps([job, body]), timeout=20, **shared.PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Check message history before retrying: {shared.PC.subprocess_error(ex)}"
	if proc.returncode:
		return False, (proc.stderr or proc.stdout).strip()
	return True, json.loads(proc.stdout.splitlines()[-1])


def _question_write(action, n=None, text="", project=None, revision=None, topic=None, decision=None, bookmarked=None, read=None, auto=None):
	"""Send data on stdin to the guarded ledger writer in the same environment as other dashboard actions."""
	env, _ = actions_core._master_env()
	payload = [action, n, text, project, revision]
	if topic is not None or decision is not None or bookmarked is not None or read is not None or auto is not None:
		payload.append({"topic": topic, "decision": decision, "bookmarked": bookmarked, "read": read, "auto": auto})
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"from smk.cli import command_errors\n"
		"with command_errors():\n"
		"    from smk.base.flat import submod\n"
		"    action, n, text, project, revision, *extra = json.load(sys.stdin)\n"
		"    options = extra[0] if extra else {}\n"
		"    submod('ledger')\n"
		"    from smk.ledger import api as ledger\n"
		"    if action == 'answer': ledger.q_answer(n, text, revision=revision, dashboard=True)\n"
		"    elif action == 'close-prompt': ledger.q_answer(n, text, revision=revision, track=False)\n"
		"    elif action == 'review':\n"
		"        ledger.q_review(n, revision=revision, dashboard=True, **options['decision'])\n"
		"    elif action == 'bookmark':\n"
		"        ledger.set_question_bookmark(n, options['bookmarked'])\n"
		"        print(json.dumps({'question_id': n, 'bookmarked': options['bookmarked']}))\n"
		"    elif action == 'read':\n"
		"        ledger.set_question_read(n, options['read'], revision)\n"
		"        print(json.dumps({'question_id': n, 'read': options['read']}))\n"
		"    elif action == 'export':\n"
		"        topics, auto = submod('question_topics'), options.get('auto')\n"
		"        try: print(json.dumps(topics.export(n, revision) if auto is None else topics.set_auto(n, auto == 'on', revision)))\n"
		"        except OSError as ex: raise master.KitError('Could not export decisions: ' + str(ex))\n"
		"    else: print(json.dumps({'question_id': ledger.chat_write(action, n, text, project, revision, options.get('topic'))}))\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, shared.KIT_DIR], cwd=shared.M.PROJECT, env=env, capture_output=True,
		                      input=json.dumps(payload), timeout=20, **shared.PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not save question: {shared.PC.subprocess_error(ex)}"
	if proc.returncode:
		return False, (proc.stderr or proc.stdout).strip()
	if action in ("answer", "review", "close-prompt"):
		return True, {"question_id": n, "message": proc.stdout.strip()}
	data = json.loads(proc.stdout.splitlines()[-1])
	if action in ("export", "bookmark", "read"):
		return True, data
	n = data["question_id"]
	return True, {"question_id": n, "message": f"Q{n} saved"}


def _answer_question(qid, answer, revision=None, *, close=False):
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
	if len(text) > 4000:
		return False, "answer exceeds 4000 chars"
	return _question_write("close-prompt" if close else "answer", n, text, revision=revision)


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
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15,
		)
	except Exception:
		pass
	return True, f"Q{str(qid).lstrip('Qq')} closed."
