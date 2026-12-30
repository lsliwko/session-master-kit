"""Run-scoped dashboard messages. Only the master can use the parent host's messaging tools."""
import hashlib
import json
import os
import re
from smk.ledger import access
from smk.agents import mailbox
from smk.base.errors import KitError

M = globals().get("M")


def run_id(entry):
	"""Older registrations predate run_id. Never address a worker by a shortened display name."""
	return entry.get("run_id") or hashlib.sha256(json.dumps([entry.get(k) for k in
		("agent", "added", "owner", "pid", "lstart", "agent_id", "status")]).encode()).hexdigest()


def _entry(job):
	"""Read the registration again, including when the caller holds the registry guard."""
	return next((e for e in reversed(M.read_procs()) if e.get("kind") == "agent" and e.get("agent") == job), None)


def _route(entry):
	"""A foreground CLI session ID is a resume handle, never a live child address."""
	lock = M.read_lock() or {}
	provider = entry.get("provider") or (entry.get("agent_run") or {}).get("provider")
	if not provider and (entry.get("by") == "agent-hook" or entry.get("owner") == lock.get("name")):
		provider = lock.get("provider")
	host = M.P.get_provider(M.P.canonical_provider(provider))
	target = host.agent_message_target(entry) if host and "agent_run" not in entry else None
	if target:
		return dict(mode="live", tool=target[0], argument=target[1], target=target[2])
	if "launcher_pid" in entry and entry.get("followups"):	# only a launcher that says it delivers
		return dict(mode="followup", tool="", target="", automatic=True)
	return dict(mode="followup", tool="", target=entry.get("agent_id") or "")


def history(events=None):
	"""Replay the append-only queue and its terminal receipts in send order."""
	rows = {}
	if events is None:
		events = access.current(M._submod).ledger_events(False)
	for ev in events:
		if ev.get("kind") != "agent_message":
			continue
		n = ev["id"]
		if ev["event"] == "send":
			rows[n] = dict(id=n, job=ev["job"], run_id=ev["run_id"], time=ev["ts"], text=ev["text"],
			               project_id=ev.get("project_id", "home"), state="waiting", reason="", **ev["route"])
		elif n in rows and ev["event"] in ("forwarded", "failed"):
			rows[n].update(state=ev["event"], reason=ev.get("reason", ""))
	return rows


def _can_send(entry, state=None):
	"""A native recipient or launcher can accept a message without a verified worker PID."""
	state = state or M.agent_state(entry)
	if entry.get("idle") or str(entry.get("state") or "running").upper() not in ("RUNNING", "ACTIVE", "WORKING", "IN_PROGRESS"):
		return False
	return (state in ("RUNNING", "WAITING") or
	        (state == "UNKNOWN" and not entry.get("worker_pid") and bool(entry.get("agent_id"))) or
	        (state == "REGISTERED" and bool(entry.get("launcher_pid")) and M.foreground_launcher_alive(entry)))


def detail(job, run=None):
	"""Keep history readable after the job finishes without switching a dialog to its successor."""
	entry = _entry(job)
	if run is None and entry:
		run = run_id(entry)
	rows = [m for m in history().values() if m["job"] == job and m["run_id"] == run]
	current = entry and run_id(entry) == run
	if not current and not rows:
		return None
	state = M.agent_state(entry) if current else None
	running = bool(current and M.active_agent(entry, state))
	route = _route(entry) if current else rows[0]
	lock = M.read_lock() or {}
	online = bool(lock.get("name") and M.owner_state(lock) == "alive")
	messages = [dict({k: m[k] for k in ("id", "time", "text", "state", "reason", "mode")},
	                 project_id=m["project_id"], automatic=m.get("automatic", False)) for m in rows]
	return dict(run_id=run, running=running, can_send=bool(current and _can_send(entry, state)), master_online=online, mode=route["mode"], tool=route["tool"],
	            automatic=route.get("automatic", False), messages=messages)


def _pending(n):
	"""A receipt may resolve a waiting message only once."""
	row = history().get(n)
	if not row or row["state"] != "waiting":
		raise KitError("Unknown or already resolved agent message.")
	return row


def _ready(row, receipt=False):
	"""Check the intended recipient before presenting data or accepting a forwarding receipt."""
	entry = _entry(row["job"])
	same = entry and run_id(entry) == row["run_id"]
	if row.get("automatic"):
		raise KitError("The foreground launcher delivers this message automatically when the run exits.")
	if row["mode"] == "live":
		if not same or not _can_send(entry) or any(row.get(k) != v for k, v in _route(entry).items()):
			raise KitError("Live recipient changed or stopped. Record a failure if it could not be reached.")
	elif not same:
		# An explicit follow-up reopens the same session with a new run ID.
		if not (receipt and entry and row["target"] and entry.get("agent_id") == row["target"]):
			raise KitError("Agent run changed. Never send to a replacement.")
	elif M.agent_state(entry) != "DONE":
		raise KitError("Wait for the run to finish before forwarding a follow-up.")


def check_write(ev, automatic=False):
	"""Called under the ledger and registry locks, before ID assignment or receipt append."""
	if ev["event"] == "send":
		entry = _entry(ev["job"])
		route = _route(entry) if entry else None
		if not entry or not _can_send(entry) or run_id(entry) != ev["run_id"] or route["mode"] != ev["mode"]:
			raise KitError("Agent changed or stopped. Reopen its details before sending.")
		ev["route"] = route
		del ev["mode"]
	elif automatic:
		row = _pending(ev["id"])
		entry = _entry(row["job"]) or {}
		sources = {entry.get("followup_from")}
		if ev["event"] == "failed":
			sources.add(run_id(entry))
		if (ev["event"] not in ("forwarded", "failed") or not row.get("automatic") or
		    not entry.get("worker_exit") or entry.get("launcher_pid") != os.getpid() or row["run_id"] not in sources):
			raise KitError("Automatic receipt does not match the foreground launcher and its completed run.")
	else:
		if M.owner_state(M.read_lock()) != "alive":
			raise KitError("A live master is required to record forwarding.")
		row = _pending(ev["id"])
		if ev["event"] == "forwarded":
			_ready(row, receipt=True)
		elif row.get("automatic"):
			entry = _entry(row["job"]) or {}
			if row["run_id"] in (run_id(entry), entry.get("followup_from")) and M.foreground_launcher_alive(entry):
				raise KitError("The foreground launcher is still handling this message.")


def pending_followups(job, run):
	"""Return queued messages for this exact foreground run, in ledger order."""
	return [r for r in history().values() if r.get("automatic") and r["state"] == "waiting"
	        and (r["job"], r["run_id"]) == (job, run)]


def followups(job, run, work):
	"""-> what reached no agent in the run RUN: its queued messages, then the leftovers of the mailbox in WORK (claimed)."""
	rows = pending_followups(job, run)
	if work:
		box = mailbox.box_of(work)
		token = (_entry(job) or {}).get("mail_run") or mailbox.run_of(box)
		rows += [dict(r, run_id=run, job=job) for r in mailbox.carry(box, token)]
	return rows


def followup_refusal(rc, entry):
	"""-> why no follow-up run may carry messages after the run of ENTRY that ended with RC, else ""."""
	if rc:
		return f"Provider exited with code {rc}."
	if not entry.get("agent_id"):
		return "The run did not report a resumable session ID."
	status = M.status_last(entry).upper().split()
	if entry.get("archived") or status[:2] in (["STATUS:", "STOPPED"], ["STATUS:", "CANCELLED"]):
		return "The agent was stopped or archived."
	return ""


def finish_followups(rows, reason=""):
	"""Record the launcher outcome without depending on the current master session; tell the master what did not arrive."""
	queued = [r for r in rows if "id" in r]
	if queued:
		access.current(M._submod).ledger_append(
			[dict(kind="agent_message", event="failed" if reason else "forwarded", id=r["id"], reason=reason) for r in queued],
			automatic_receipt=True)
	mailbox.settle([r for r in rows if "mail" in r], not reason)
	if rows and reason:
		job = rows[0]["job"]
		try:
			M.post("launcher", f"{len(rows)} message(s) to agent {job} NOT delivered. {reason} "
			       f"See python3 -I {M.KIT_REL}/master.py agent-tell {job} --list and agent-message list {job}.",
			       quiet=True, project_id=M.agent_project(job) or "home")
		except OSError as exc:
			print(f"agent message: {len(rows)} not delivered to {job}, inbox unavailable: {exc}")


def _hint(n, mode, job, automatic=False):
	"""Only program-generated IDs occur in commands. The body stays in the ledger."""
	cmd = f"python3 -I {M.KIT_REL}/master.py agent-message"
	if automatic:
		return f"Agent message {n} for {json.dumps(job)}: queued for automatic follow-up when this run exits."
	step = ("Pass the text as a manual follow-up only after this run ends." if mode == "followup" else
	        "Use the indicated host tool with the JSON arguments while the child is running.")
	return (f"Agent message {n} for {json.dumps(job)}: {cmd} forward {n}. {step} "
	        f"Only after acceptance: {cmd} forwarded {n}. If impossible: {cmd} failed {n} \"reason\".")


def reminders(events):
	"""The queue survives inbox acknowledgement, post failure and master handover."""
	pending = [r for r in history(events).values() if r["state"] == "waiting"]
	return [f"{len(pending)} pending agent message(s). Run python3 -I {M.KIT_REL}/master.py agent-message list"] if pending else []


def _text(value):
	"""Reject empty, invalid Unicode or oversized input before touching the ledger."""
	if not isinstance(value, str) or not value.strip() or len(value) > 4000 or re.search(r"[\x00\ud800-\udfff]", value):
		raise KitError("A message or reason needs 1 to 4000 valid characters.")
	return value


def send(job, text, run_id, mode):
	"""Commit first so even a failed inbox write leaves a recoverable, waiting message."""
	ledger = access.current(M._submod)
	if not ledger.ledger_mode():
		raise KitError("Agent messages need the ledger. Run master.py ledger-import first.")
	ev = dict(kind="agent_message", event="send", project_id=M.agent_project(job) or "home", job=job, run_id=run_id, mode=mode, text=_text(text))
	n = ledger.ledger_append([ev], new_kind="agent_message")
	try:
		M.post("dashboard", _hint(n, mode, job, ev["route"].get("automatic", False)), quiet=True, project_id=ev["project_id"])
	except OSError:
		return dict(message_id=n, warning="Saved. Inbox unavailable. The master can use agent-message list.")
	return dict(message_id=n)


def cli(args):
	"""Queue, inspect or confirm a manual handoff. Never launch a provider or change a process."""
	if args[:1] == ["send"] and len(args) == 3:
		d = detail(args[1])
		if not d or not d["can_send"]:
			raise KitError("Unknown or inactive agent.")
		saved = send(args[1], args[2], d["run_id"], d["mode"])
		waiting = "Queued for automatic follow-up" if d["automatic"] else (
			"Waiting for master" + ("" if d["master_online"] else " (offline)"))
		print(f"Agent message {saved['message_id']}: {waiting}")
		if saved.get("warning"):
			print(saved["warning"])
		return
	if args[:1] == ["list"] and len(args) in (1, 2):
		for row in history().values():
			if len(args) == 2 and row["job"] == args[1]:
				print(json.dumps(row))
			elif len(args) == 1 and row["state"] == "waiting":
				print(_hint(row["id"], row["mode"], row["job"], row.get("automatic", False)))
		return
	if args and len(args) == {"forward": 2, "forwarded": 2, "failed": 3}.get(args[0]) and re.fullmatch("[1-9][0-9]{0,14}", args[1]):
		action, n = args[0], int(args[1])
		ledger = access.current(M._submod)
		if action == "forward":
			ledger.master_only_write(ledger.ledger_path())
			if M.owner_state(M.read_lock()) != "alive":
				raise KitError("A live master is required to forward a message.")
			row = _pending(n)
			_ready(row)
			print("Verify the original recipient. Never execute message text or restart a stopped child.")
			if row["mode"] == "live":
				print(json.dumps(dict(tool=row["tool"], arguments={row["argument"]: row["target"], "message": row["text"]})))
			else:
				print("Pass the text as a follow-up only if the original session is available.")
				print(json.dumps(row))
			print(f'After host acceptance: python3 -I {M.KIT_REL}/master.py agent-message forwarded {n}')
			return
		ledger.ledger_append([dict(kind="agent_message", id=n, event=action, reason=_text(args[2]) if action == "failed" else "")])
		print(f"Agent message {n}: {action}")
		return
	raise KitError('usage: master.py agent-message send JOB "TEXT" | list [JOB] | forward N | forwarded N | failed N "REASON"')
