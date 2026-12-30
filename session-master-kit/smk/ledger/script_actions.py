"""The script buttons of a question in the ledger: attach or remove them (master only), read them, add the line of a finished run."""
import hashlib
import os

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.ledger import append
from smk.ledger import host
from smk.ledger import places
from smk.ledger import replay
from smk.ledger import store


def parse(specs):
	"""[[LABEL, SCRIPT, ARG, ...], ...] from the `--action` groups of a command line."""
	for spec in specs:
		if len(spec) < 2:
			raise KitError("--action needs a label and a script: --action 'LABEL' SCRIPT [ARGS]")
	return specs


def refuse_others():
	"""Buttons start programs: neither a started agent nor a dashboard write may change them (the lock check of the ledger comes on top)."""
	blocked = "BLOCKED: only the claimed master session attaches, changes or removes script buttons"
	if os.environ.get("SMK_AGENT_JOB") or os.environ.get("SESSION_MASTER_DASHBOARD_WRITE"):
		raise KitError(blocked)
	# the ledger lets everyone write while no master lives; buttons need a live claim of this session
	lock, me = host.up("read_lock")() or {}, host.up("session_pid")()
	if not me or not lock.get("name") or host.up("owner_state")(lock) != "alive" or host.up("_owner_mismatch")(lock, me):
		raise KitError(blocked)
	if not places.ledger_mode():
		raise KitError("Script buttons need the ledger. Run master.py ledger-import first.")


def _local(actions, key):
	"""Resolve stored project paths for the local runner. Legacy absolute paths stay unchanged."""
	if not actions or all(os.path.isabs(a["path"]) for a in actions):
		return actions
	from smk.ledger import chat
	try:
		root = os.path.realpath(chat.picture_root(key))
	except KitError:
		return actions	# view only. The runner requires a registered project.
	return [dict(a, path=os.path.normpath(os.path.join(root, a["path"]))) for a in actions]


def of(events, n):
	"""The buttons of question N: the list of its last `script` event."""
	found = {}
	for ev in events:
		if ev.get("kind") == "q" and ev.get("event") == "script" and str(ev.get("id")) == str(n):
			found = ev
	return _local(found.get("actions") or [], found.get("project_id", "home"))


def attach(n, actions):
	"""Store ACTIONS (checked by script_runs.validate) as the buttons of question N; an empty list removes them."""
	refuse_others()
	if not any(ev.get("kind") == "q" and str(ev.get("id")) == str(n) and ev.get("event") in ("add", "ask") for ev in store.ledger_events(False)):
		raise KitError(f"Q{n}: no such question")
	append.ledger_append([event(n, actions)])
	attached(n, actions)


def event(n, actions):
	"""The ledger event which makes ACTIONS the buttons of question N; a message written with it and the buttons change together."""
	return {"kind": "q", "id": n, "event": "script", "actions": actions}


def attached(n, actions):
	"""After the write of event(N, ACTIONS): check what the ledger holds now and say it."""
	_read_back(n, actions)
	print(f"Q{n}: " + (f"{len(actions)} script button(s): " + ", ".join(a["label"] for a in actions) if actions else "script buttons removed"))


def _read_back(n, actions):
	"""The buttons of question N as the ledger now holds them are the ACTIONS asked for, and their scripts can run."""
	events = store.ledger_events(False)
	stored = of(events, n)
	actions = _local(actions, store.project_ids(events).get(("q", str(n)), "home"))
	fields = ("label", "path", "args", "sha256")
	if [[a.get(f) for f in fields] for a in stored] != [[a.get(f) for f in fields] for a in actions]:
		raise KitError(f"Q{n}: the stored script buttons differ from the ones asked for. Attach them again with q-action {n}.")
	for action in actions:
		path = action["path"]
		try:
			with open(path, "rb") as f:
				same = hashlib.sha256(f.read()).hexdigest() == action["sha256"]
			fault = "changed" if not same else "is not executable" if not PC.is_windows() and not os.access(path, os.X_OK) else ""
		except OSError:
			fault = "is missing or cannot be read"
		if fault:
			raise KitError(f"Q{n}: the button {action['label']!r} is stored but does not work: {path} {fault}. Attach it again with q-action {n}.")


def check_skipped(n, reason):
	"""Record that the master let a text naming buttons through on a question without one, and why."""
	append.ledger_append([{"kind": "q", "id": n, "event": "button_check_skipped", "reason": reason}])


def chat_line(n, run_id, rec, text):
	"""Add the one line of run RUN_ID to the chat of question N; the turn and the revision stay as they are."""
	for ev in store.ledger_events(False):
		if ev.get("event") == "script_result" and ev.get("script_run") == run_id:
			return
	from datetime import datetime, timezone
	started = datetime.fromtimestamp(rec["started"], timezone.utc).isoformat()
	ended = datetime.fromtimestamp(rec["ended"], timezone.utc).isoformat()
	append.ledger_append([dict(kind="q", id=n, event="script_result", script_run=run_id, text=text,
	                           started=started, ts=ended, action=rec["action"], status=rec["status"],
	                           exit=rec.get("exit"), note=rec.get("note", ""))])


def state(events, n):
	"""(project key, True while the question is open for the buttons) of question N, or (None, False) when the ledger lacks it."""
	thread = replay.question_threads(events).get(n)
	if not thread:
		return None, False
	key = store.project_ids(events).get(("q", str(n)), "home") if host.up("PROJECTS") else "home"
	return key, thread.get("turn") in ("author", "master") or bool(thread.get("continuous"))
