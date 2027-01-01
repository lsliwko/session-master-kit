"""What the buttons do for questions and agent messages."""
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress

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


# What these actions return is known once the ledger holds them and the master is told: the page does not wait for the lists.
SETTLED_ACTIONS = ("answer", "close-prompt", "review", "ask", "followup", "close", "set", "title")
NOTICED_ACTIONS = ("answer", "review", "ask", "followup")	# a message for the master
WRITE_TIMEOUT = 20	# seconds a write may take until it is saved
_GOING_ON = set()	# the threads that wait for the children which still write lists, or send a late notice


class _Late:
	"""Output of the child: it saves, tells the master and writes the lists also when the server that reads it has ended."""

	def __init__(self, out):
		"""OUT = the stream."""
		self.out = out

	def write(self, text):
		"""Write TEXT, or nothing without a reader."""
		try:
			self.out.write(text)
			self.out.flush()
		except OSError:
			pass
		return len(text)

	def flush(self):
		"""Every write is flushed."""

	def __getattr__(self, name):
		"""Anything else is asked of the stream."""
		return getattr(self.out, name)


# One child is started before an answer comes: its modules are loaded and the ledger is read, so the answer pays for its own write alone.
# "on": the dashboard server runs. "child": (what it was started with, process).
_AHEAD = {"on": False, "lock": threading.Lock(), "child": None}
AHEAD_SECONDS = 1200	# an unused one ends then: a page that shows a question starts the next


def _start(argv, env):
	"""Start the writer child ARGV; it outlives this server."""
	return subprocess.Popen(argv, cwd=shared.M.PROJECT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                        **{**shared.PC.text_kwargs(), **shared.PC.detach_kwargs()})


def _started_with(argv, env):
	"""What must be the same for a waiting child to be used: command, environment with the master's identity, kit version and settings."""
	from smk.dashboard import snapshot_cache
	from smk.project import config
	record = getattr(shared.M, "PROJECT_RECORD", None)
	return argv, env, snapshot_cache._file_sig(*shared.M.VERSION_PATHS, *(config.config_paths(record.path, record.kit_dir) if record else ()))


def _taken(argv, env):
	"""The waiting child, or None when there is none for this write."""
	with _AHEAD["lock"]:
		child, _AHEAD["child"] = _AHEAD["child"], None
	if child and child[0] == _started_with(argv, env) and child[1].poll() is None:
		return child[1]
	_end(child)
	return None


def _end(child):
	"""End the waiting child CHILD, which has no write yet: without data it only leaves."""
	if child:
		for pipe in (child[1].stdin, child[1].stdout, child[1].stderr):
			with suppress(OSError):
				pipe.close()
		_go_on(child[1].wait)


def start_ahead():
	"""Have a writer child ready for the next answer, started in the background."""
	if _AHEAD["on"] and _AHEAD["child"] is None:
		threading.Thread(target=_start_ahead, daemon=True).start()


def _start_ahead():
	argv = [sys.executable, "-I", "-c", _WRITER, shared.KIT_DIR]
	try:
		with _AHEAD["lock"]:
			if _AHEAD["child"] is not None:
				return
			env, _ = actions_core._master_env()
			child = _AHEAD["child"] = _started_with(argv, env), _start([*argv, "ahead"], env)
	except Exception as ex:	# the answer starts its own
		print(f"dashboard: no question writer ahead: {ex}", file=sys.stderr)
		return
	timer = threading.Timer(AHEAD_SECONDS, _unused, (child,))
	timer.daemon = True
	timer.start()


def _unused(child):
	"""End CHILD when it still waits."""
	with _AHEAD["lock"]:
		if _AHEAD["child"] is not child:
			return
		_AHEAD["child"] = None
	_end(child)


def _payload():
	"""In the child: the data of its write. One started ahead reads the ledger first; None when no data comes, then it leaves."""
	if len(sys.argv) > 2:
		from smk.base.flat import submod
		access.current(submod)
		from smk.ledger import store
		store.read_ahead()
	text = sys.stdin.read()
	return json.loads(text) if text else None


def _run_writer(argv, payload, env, ticket):
	"""Run the one-shot child ARGV: a CompletedProcess once it ended or said on both streams that its answer is complete (TICKET:done).
	It then goes on by itself, and what it still reports goes to the log. TimeoutExpired as from subprocess.run."""
	proc = _taken(argv, env) or _start(argv, env)
	texts, told, marks = ([], []), (threading.Event(), threading.Event()), []

	def read(pipe, lines, done):
		"""Collect the lines of PIPE until the mark or its end; later ones are logged."""
		with pipe:
			for line in pipe:
				if done.is_set():
					if line.strip() and pipe is proc.stderr:
						print("dashboard: question writer: " + line.rstrip(), file=sys.stderr)
				elif line.rstrip() == ticket + ":done":
					marks.append(pipe)
					done.set()
				else:
					lines.append(line)
		done.set()

	for args in zip((proc.stdout, proc.stderr), texts, told):
		threading.Thread(target=read, args=args, daemon=True).start()
	try:
		with proc.stdin:
			proc.stdin.write(payload)
	except OSError:	# it ended before it read: its exit code tells
		pass
	until = time.monotonic() + WRITE_TIMEOUT
	try:
		if not all(done.wait(max(0, until - time.monotonic())) for done in told):
			raise subprocess.TimeoutExpired(argv, WRITE_TIMEOUT)
		if len(marks) < 2:	# it ended
			proc.wait(max(0.1, until - time.monotonic()))
	except subprocess.TimeoutExpired as ex:
		proc.kill()
		proc.wait()
		told[1].wait(1)	# what it said last is still on its way
		ex.stderr = "".join(texts[1])
		raise
	if len(marks) == 2:
		_GOING_ON.difference_update([t for t in _GOING_ON if not t.is_alive()])
		_go_on(lambda: _ended(proc, argv, env, ticket))
	return subprocess.CompletedProcess(argv, 0 if len(marks) == 2 else proc.returncode, "".join(texts[0]), "".join(texts[1]))


def _ended(proc, argv, env, ticket):
	"""Wait for the end of the answered child PROC, let another one write the lists it could not write, and have the next one ready."""
	if proc.wait():
		lists = subprocess.run(argv, cwd=shared.M.PROJECT, env=env, capture_output=True, input=json.dumps([ticket, "lists", None, "", None, None]), **shared.PC.text_kwargs())
		if lists.returncode:
			print("dashboard: the task and question lists are not up to date: " + lists.stderr.strip(), file=sys.stderr)
	start_ahead()


def _go_on(work):
	"""Run WORK beside the page, which does not wait for it."""
	thread = threading.Thread(target=work, daemon=True)
	thread.start()
	_GOING_ON.add(thread)


def _post_note(n, text):
	"""Post TEXT about question N to the master inbox."""
	env, _lock = actions_core._master_env()
	subprocess.run([sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py"), "post", "--from", "dashboard", *actions_core._post_project("q", n), text],
	               cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15, check=True)


def _notice_again(n):
	"""Tell the master of the saved message in Q<N>: its writer ended before its notice or could not send it. Told twice is better than never."""
	try:
		_post_note(n, f"Author message saved in Q{n}, its first notice may be missing. See master.py q-show {n}.")
	except Exception as ex:
		print(f"dashboard: Q{n} saved, no notice for the master: {ex}", file=sys.stderr)


def writers_done():
	"""Wait until the lists and late notices of all answered writes are there."""
	for waits in list(_GOING_ON):
		waits.join()


@contextmanager
def _question_writer(ticket, *, auto_export=False, settles=False):
	"""In the one-shot child, bound individual lock waits and flush a private receipt before views and inbox. A write that SETTLES waits
	longer for the ledger: the writer before it may still hold it for the lists."""
	from smk.session import locking
	from smk.base import platform_compat as PC
	from smk.base.errors import KitError
	from smk.base.flat import submod
	locking.LOCK_WAIT = 8.0 if settles else 5.0 if auto_export else 2.0
	access.current(submod)
	from smk.ledger import append, host
	append.question_published.set(lambda n: print(f"\n{ticket}:{n}", file=sys.stderr, flush=True))

	def settled():
		"""Once: end both streams for the waiting page."""
		host.question_settled.set(None)
		locking.LOCK_WAIT = 60.0	# nobody waits for the lists any more, and no other write may bring them up to date
		for name in ("stdout", "stderr"):
			print(f"\n{ticket}:done", file=getattr(sys, name))

	if settles:
		sys.stdout, sys.stderr = _Late(sys.stdout), _Late(sys.stderr)
		host.question_settled.set(settled)
	try:
		yield
	except (PC.state_files().LockTimeout, KitError) as ex:
		# Ownership checks and exports can wrap a lock timeout in a command error.
		if not any(isinstance(e, PC.state_files().LockTimeout) for e in (ex, ex.__context__)):
			raise
		raise KitError(f"\n{ticket}:busy") from ex


# The one-shot child of _question_write. Its argument after the kit folder: read ahead, then wait for the data.
_WRITER = (
	"import json, sys\n"
	"sys.path.insert(0, sys.argv[1])\n"
	"import master\n"
	"from smk.cli import command_errors\n"
	"from smk.dashboard.actions_questions import SETTLED_ACTIONS, _payload, _question_writer\n"
	"ticket, action, n, text, project, revision, *extra = _payload() or sys.exit()\n"
	"options = extra[0] if extra else {}\n"
	"with command_errors(), _question_writer(ticket, auto_export=action == 'export' and options.get('auto') is not None, settles=action in SETTLED_ACTIONS):\n"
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
	"    elif action == 'lists':\n"
	"        from smk.ledger import views\n"
	"        views.write_view('t', 'q')\n"
	"    elif action == 'merge': ledger.q_merge(options['open'], n, {options['open']: options['revisions'][0], n: options['revisions'][1]}, dashboard=True)\n"
	"    elif action == 'split': ledger.q_split(options['source'], text, options['title'], revision, author=True)\n"
	"    elif action == 'export':\n"
	"        from smk.ledger import question_topics\n"
	"        topics, auto = for_master(question_topics, master._submod), options.get('auto')\n"
	"        try: print(json.dumps(topics.export(n, revision) if auto is None else topics.set_auto(n, auto == 'on', revision)))\n"
	"        except OSError as ex: raise master.KitError('Could not export decisions: ' + str(ex))\n"
	"    else: print(json.dumps({'question_id': ledger.chat_write(action, n, text, project, revision, options.get('topic'), bookmark=bool(options.get('bookmark_new')))}))\n"
)


def _question_write(action, n=None, text="", project=None, revision=None, topic=None, decision=None, bookmarked=None, read=None, auto=None, bookmark_new=False, link=None):
	"""Send data on stdin to the guarded ledger writer in the same environment as other dashboard actions."""
	from smk.dashboard import api_core
	env, _ = actions_core._master_env()
	ticket = os.urandom(16).hex()
	payload = [ticket, action, n, text, project, revision]
	if topic is not None or decision is not None or bookmarked is not None or read is not None or auto is not None or bookmark_new or link:
		payload.append({"topic": topic, "decision": decision, "bookmarked": bookmarked, "read": read, "auto": auto, "bookmark_new": bookmark_new, **(link or {})})

	try:
		argv = [sys.executable, "-I", "-c", _WRITER, shared.KIT_DIR]
		if action in SETTLED_ACTIONS:
			proc = _run_writer(argv, json.dumps(payload), env, ticket)
		else:
			proc = subprocess.run(argv, cwd=shared.M.PROJECT, env=env, capture_output=True, input=json.dumps(payload), timeout=WRITE_TIMEOUT, **shared.PC.text_kwargs())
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
		unheard = re.search(r"(?m)^.* saved\. Inbox (notification )?unavailable:", err)
		if action in NOTICED_ACTIONS and (interrupted or proc.returncode or unheard):
			_go_on(lambda: _notice_again(n))
		if action == "task-bookmark" and (interrupted or proc.returncode):
			return True, {"task_id": n, "bookmarked": bookmarked, "message": f"T{n} saved. View refresh or notification may be incomplete. Do not resend."}
		if interrupted or proc.returncode:
			data = {"question_id": n, "message": f"Q{n} saved. View refresh or notification may be incomplete. Do not resend."}
			if action == "read":
				data["read"] = read
			if action == "bookmark":
				data["bookmarked"] = bookmarked
			return True, data
		if unheard:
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
		_post_note(n, f"Question Q{n} closed from dashboard: {clean_reason[:200]}")
	except Exception:
		return True, f"Q{msg['question_id']} closed. Inbox notification unconfirmed. Do not resend."
	return True, msg["message"]
