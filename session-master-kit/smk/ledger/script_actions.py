"""The script buttons of a question in the ledger: attach or remove them (master only), read them, add the line of a finished run."""
import os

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


def of(events, n):
	"""The buttons of question N: the list of its last `script` event."""
	found = []
	for ev in events:
		if ev.get("kind") == "q" and ev.get("event") == "script" and str(ev.get("id")) == str(n):
			found = ev.get("actions") or []
	return found


def attach(n, actions):
	"""Store ACTIONS (checked by script_runs.validate) as the buttons of question N; an empty list removes them."""
	refuse_others()
	if not any(ev.get("kind") == "q" and str(ev.get("id")) == str(n) and ev.get("event") in ("add", "ask") for ev in store.ledger_events(False)):
		raise KitError(f"Q{n}: no such question")
	append.ledger_append([{"kind": "q", "id": n, "event": "script", "actions": actions}])
	print(f"Q{n}: " + (f"{len(actions)} script button(s): " + ", ".join(a["label"] for a in actions) if actions else "script buttons removed"))


def chat_line(n, run_id, text):
	"""Add the one line of run RUN_ID to the chat of question N; the turn and the revision stay as they are."""
	for ev in store.ledger_events(False):
		if ev.get("event") == "script_result" and ev.get("script_run") == run_id:
			return
	append.ledger_append([{"kind": "q", "id": n, "event": "script_result", "script_run": run_id, "text": text}])


def state(events, n):
	"""(project key, True while the question is open for the buttons) of question N, or (None, False) when the ledger lacks it."""
	thread = replay.question_threads(events).get(n)
	if not thread:
		return None, False
	key = store.project_ids(events).get(("q", str(n)), "home") if host.up("PROJECTS") else "home"
	return key, thread.get("turn") in ("author", "master") or bool(thread.get("continuous"))
