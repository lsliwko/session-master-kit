"""Build complete ledger records after command validation, and project current facts for views."""
import re

from smk.base.errors import KitError
from smk.ledger import host
from smk.ledger import revisions


KINDS = {"t": "T", "q": "Q", "agent_message": "M"}
TURNS = ("add", "ask", "reply", "followup", "answer", "reopen", "superseded")
STAGES = ("status", "pause", "resume", "prerelease", "postrelease", "done", "reopen")


def _body(event, order):
	"""Identity is in the record key. Keep the fact's original time, owner and display metadata."""
	return dict({k: v for k, v in event.items() if k not in ("id", "kind", "event", "_progress", "_est")}, order=order)


def _number(body):
	"""Disambiguate multiple changes to the same item within a command."""
	return "%s.%s" % tuple(body["order"])


def _task(put, current, ref, action, body):
	"""Dependencies remain in the task until cleared or explicitly exempted."""
	if action == "bookmark":
		put[f"{ref}/{action}"] = body
		return
	task = dict(current)
	if action == "add":
		task.update(body, stage="open", after=body.get("on", []))
		task.pop("on", None)
	elif action in ("set", "block"):
		for key in ("title", "text", "project", "only_provider", "project_id", "category", "pref_provider", "pref_model", "importance", "topic"):
			if key in body:
				task[key] = body[key]
	elif action in STAGES:
		if action == "done" or action == "prerelease" or action == "status" or (
		        action == "resume" and task.get("stage") not in ("pause", "postrelease", "prerelease")):
			task["after"] = []
		task["stage"] = {"reopen": "open", "resume": "open", "done": "closed"}.get(action, action)
		# Each transition has its own time and attribution, including repeated completions.
		key = f"{ref}/stage/{_number(body)}"
		put[key] = dict(body, stage=action)
		if action == "done":
			task["completion"] = key
			assessment = put[key].pop("_assessment", None)
			if assessment is not None:
				put[f"{ref}/assessment/{body['order'][0]}"] = dict(assessment, completion=key, project_id=task.get("project_id", "home"))
		elif action == "reopen":
			task.pop("completion", None)
	else:
		if action == "release" and task.get("completion"):
			body["completion"] = task["completion"]
		put[f"{ref}/{action}/{_number(body)}"] = body
		return
	if "on" in body and action != "add":
		task["after"] = body["on"]
		task["dependency"] = {k: v for k, v in body.items() if k in ("reason", "date", "ts", "order", "project_id", "session")}
		if action == "block" and task.get("stage") not in ("pause", "postrelease", "prerelease"):
			task["stage"] = "open"
	put[ref] = task


def _question(state, put, get, ref, action, body):
	"""Revise the thread summary, one turn or one specific receipt."""
	q = dict(get(ref) or {})
	if action in ("bookmark", "read"):
		put[f"{ref}/{action}"] = body
		return
	if action == "handled":
		for i in range(q.get("last", 0), 0, -1):
			key = f"{ref}/{i}"
			if body.get("answer_id") and get(key).get("answer_id") == body["answer_id"]:
				put[key + "/handled"] = body
				return
		raise KitError(f"Unmatched handling receipt for {ref}")
	if action not in TURNS + ("set", "edit", "close", "continuous"):
		put[f"{ref}/{action}/{_number(body)}"] = body
		return
	q["revision"] = q.get("revision", 0) + 1
	if action == "continuous":	# a flag change advances the revision, so a stale dashboard cannot overwrite a newer one
		put[f"{ref}/{action}/{_number(body)}"] = body
		put[ref] = q
		return
	for field in ("title", "topic", "project", "project_id"):
		if field in body:
			q[field] = body[field]
	if action in ("add", "ask"):
		q["starter"] = "author" if action == "ask" else "master"
	if action == "edit":
		key = f"{ref}/{q['last']}"
		turn = dict(get(key))
		if "text" in body:
			turn["revision"] = q["revision"]
		for field in ("text", "default", "snap"):
			if field in body:
				turn[field] = body[field]
		if body.get("pictures"):
			# Keep the attachment order relative to intervening q-picture commands.
			put[f"{ref}/edit/{_number(body)}"] = {k: v for k, v in body.items() if k not in ("text", "title", "default")}
		put[key] = turn
	elif action == "close":
		q["turn"] = "closed"
		put[f"{ref}/close/{_number(body)}"] = body
	elif action in TURNS:
		asks = action in ("add", "reopen") or (action == "reply" and body.get("ask"))
		if asks:
			q["turn"] = "author"
			for tid in body.pop("skip_tasks", []):
				task = f"T{tid}"
				old = get(task)
				if old and ref in old.get("after", []):
					put[task] = dict(old, after=[r for r in old["after"] if r != ref])
		elif action in ("ask", "followup") or (action == "answer" and (q.get("starter") == "author" or q.get("chat") or body.get("stays"))):
			q["turn"] = "master"
			q["chat"] = True
		else:
			q["turn"] = "answered" if action == "reply" else "closed"
		if action == "answer" and q.get("last"):
			prompt = f"{ref}/{q['last']}"
			version = state.n + 1 if prompt in put else state.versions[prompt]
			body.update(prompt=f"{prompt}@{version}", tracked=bool(body.get("answer_id") and not body.get("imported")))
		q["last"] = q.get("last", 0) + 1
		side = "author" if action in ("ask", "followup", "answer") else "master"
		put[f"{ref}/{q['last']}"] = dict(body, side=side, turn=action, revision=q["revision"])
	put[ref] = q


def _usage(state, events, put):
	"""Record the invocation once. Store explicit shares only where the standard split differs."""
	first = events[0]
	ref = "R:" + str(first["run_id"])
	tasks = [int(e["id"]) for e in events]
	run = dict(state.values.get(ref, {}))
	if run.get("tasks") and run["tasks"] != tasks:
		raise KitError(f"Conflicting task allocation for {ref}")
	run.update(tasks=tasks)
	for field in ("agent", "agent_kind", "model", "model_id", "project_id", "run_id", "provider"):
		if field in first:
			run[field] = first[field]
	if run != state.values.get(ref):
		put[ref] = run
	usage = dict(state.values.get(ref + "/usage", {}))
	if usage.pop("charged", True) is False:
		usage["unallocated"] = [k for k in ("tokens", "seconds") if usage.get(k) is not None]
	usage.setdefault("order", [state.n + 1, 0])
	for field in ("ts", "session", "kit", "date", "note", "fence"):
		if field in first:
			usage.setdefault(field, first[field])
	for field, total in (("tokens", "total"), ("seconds", "total_seconds")):
		if first.get(field) is None:
			continue
		amount = first.get(total, sum(e[field] for e in events))
		if sum(e[field] for e in events) != amount or usage.get(field) not in (None, amount):
			raise KitError(f"Conflicting {field} for {ref}")
		usage[field] = amount
		if field in usage.get("unallocated", []):
			usage["unallocated"] = [k for k in usage["unallocated"] if k != field]
			if not usage["unallocated"]:
				del usage["unallocated"]
		if any(e[field] != _share(amount, len(tasks), i) for i, e in enumerate(events)):
			shares = [dict(s) for s in usage.get("shares", [{"id": n} for n in tasks])]
			for s, e in zip(shares, events):
				s[field] = e[field]
			usage["shares"] = shares
	owners = [e.get("project_id", "home") for e in events]
	if len(set(owners)) > 1:
		usage["owners"] = owners
	put[ref + "/usage"] = usage


def _share(amount, count, index):
	"""The first task receives the whole remainder."""
	return amount // count + (amount % count if index == 0 else 0)


def command(state, events):
	"""Convert the changes of one checked command into one ordered revision."""
	first = events[0]
	put = {}
	def get(key):
		"""Read a staged value or fall back to the current ledger state."""
		return put.get(key, state.values.get(key))
	if first.get("run_id") and all(e["kind"] == "t" and e["event"] == "tokens" and not e.get("correction")
	                              and e.get("run_id") == first["run_id"] for e in events):
		_usage(state, events, put)
	else:
		for index, event in enumerate(events):
			kind, action = event["kind"], event["event"]
			body = _body(event, [state.n + 1, index])
			if kind == "push":
				put["P:" + body["hash"]] = body
				continue
			if kind not in KINDS:
				raise KitError(f"Unknown ledger record kind {kind}")
			if action == "watermark":
				put["next/" + KINDS[kind]] = int(body["max_id"]) + 1
				continue
			ref = KINDS[kind] + str(event["id"])
			if kind == "t":
				_task(put, get(ref) or {}, ref, action, body)
			elif kind == "q":
				_question(state, put, get, ref, action, body)
			elif action == "send":
				put[ref] = body
			else:
				put[ref + "/receipt"] = dict(body, delivery=action)
	meta = {k: first[k] for k in ("kit", "fence", "batch", "date", "req") if first.get(k) is not None}	# req: the SMK server's request id (a retry is never saved twice)
	return revisions.entry(state, by=first.get("session") or "unknown", project=first.get("project_id") or "home",
	                       ts=first.get("ts") or first.get("date") or "unknown", op=first["event"], put=put, **meta)


def run_rows(state):
	"""Join finished run descriptors with the single current measurement per run."""
	for key in state.values:
		if not key.startswith("R:") or "/" in key:
			continue
		run = state.values[key]
		if "time" in run:
			row = dict(run)
			row["kind"] = row.pop("agent_kind", None) or "?"
			usage = state.values.get(key + "/usage", {})
			row.update({field: usage[field] for field in ("tokens", "seconds") if usage.get(field) is not None})
			yield key, row


def allocations(run, usage):
	"""Expose per-task measurements as derived facts without storing a second total."""
	tasks = run.get("tasks", [])
	for i, task in enumerate(tasks):
		ev = {k: v for k, v in usage.items() if k not in ("owners", "shares", "charged", "unallocated") and k not in usage.get("unallocated", ())}
		for field in ("agent", "agent_kind", "model", "model_id", "project_id", "run_id", "provider"):
			if field in run:
				ev[field] = run[field]
		if "owners" in usage:
			ev["project_id"] = usage["owners"][i]
		for field, total in (("tokens", "total"), ("seconds", "total_seconds")):
			if ev.get(field) is not None and len(tasks) > 1:
				ev["split"] = len(tasks)
				ev[total] = usage[field]
				ev[field] = _share(usage[field], len(tasks), i)
		if usage.get("shares"):
			ev.update(usage["shares"][i])
		yield dict(ev, kind="t", event="tokens", id=int(task))


def facts(state):
	"""Project current records into the structured facts consumed by the existing views."""
	out = []
	for key, value in state.values.items():
		head, _, sub = key.partition("/")
		if key.startswith("next/"):
			kind = next(k for k, v in KINDS.items() if v == key[-1])
			out.append(dict(kind=kind, id=0, event="watermark", max_id=value - 1))
			continue
		if key.startswith("R:") and key.endswith("/usage") and value.get("charged", True):
			out.extend(allocations(state.values[key[:-6]], value))
			continue
		if head.startswith("P:"):
			out.append(dict(value, kind="push", id=0, event="push"))
			continue
		if not re.fullmatch("[TQM][0-9]+", head) or sub == "progress" or sub.startswith(("correction/", "assessment/")):
			continue
		n = int(head[1:])
		action = sub.split("/")[0]
		data = dict(value)
		if head.startswith("T"):
			kind = "t"
			if not sub:
				action = "add"
				dep = data.pop("dependency", None)
				after = data.pop("after", [])
				if dep and after:
					out.append(dict(dep, kind=kind, id=n, event="block", on=after))
				elif after:
					data["on"] = after
				data.pop("stage", None)
			elif action == "stage":
				action = data.pop("stage")
		elif head.startswith("Q"):
			kind = "q"
			if not sub:
				continue
			if head in state.values:
				data["thread_revision"] = state.values[head]["revision"]
			if sub.isdigit():
				action = data.pop("turn")
				if sub == "1":
					q = state.values[head]
					for field in ("title", "project", "project_id", "topic"):
						if field in q:
							data[field] = q[field]
			elif sub.endswith("/handled"):
				action = "handled"
			if head in state.values and action in ("add", "ask", "reply", "edit", "set"):
				for field in ("project", "project_id"):
					if field in state.values[head]:
						data[field] = state.values[head][field]
		else:
			kind = "agent_message"
			action = data.pop("delivery") if sub else "send"
		out.append(dict(data, kind=kind, id=n, event=action))
	out.sort(key=lambda data: data.get("order", [0, 0]))
	names = host.project_names()
	for fact in out:
		fact.pop("order", None)
		# Stored lines keep their old spelling; every reader gets the listed name.
		if names and isinstance(fact.get("project"), str):
			fact["project"] = names.read(fact["project"], fact.get("project_id"))
		# A prior status or answer must not undo a later project assignment.
		prefix = KINDS.get(fact["kind"])
		current = state.values.get(prefix + str(fact["id"]), {}) if prefix in ("T", "Q") else {}
		fact["project_id"] = current.get("project_id", fact.get("project_id", "home"))
	return out


def active(state, events=None):
	"""Limit active views to unarchived items, retaining author metadata and issued IDs."""
	archived = {k[8:] for k in state.values if k.startswith("archive/")}
	if events is None:
		events = facts(state)
	if not archived:
		return events
	rows = [e for e in events if e["event"] in ("read", "bookmark") or
	        KINDS.get(e["kind"], "") + str(e["id"]) not in archived]
	for kind, prefix in KINDS.items():
		if any(key.startswith(prefix) for key in archived):
			rows.append(dict(kind=kind, id=0, event="watermark", max_id=state.next_ids[prefix] - 1))
	return rows
