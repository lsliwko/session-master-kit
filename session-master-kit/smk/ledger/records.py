"""Build complete ledger records after command validation, and project current facts for views."""
import operator
import re
import sys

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
		if "text" in body and task.get("imported"):
			task["text_set"] = True	# the verbatim entry is rewritten with this text, also with its first line alone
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


def _only_answered(get, ref, q):
	"""True when nothing but a staying answer made the thread a conversation."""
	turns = [get(f"{ref}/{i}") or {} for i in range(1, q.get("last", 0) + 1)]
	if q.get("starter") == "author" or any(t.get("turn") in ("ask", "followup") or t.get("turn") == "reply" and t.get("ask") for t in turns):
		return False
	return any(t.get("turn") == "answer" and t.get("stays") for t in turns)


def _question(state, put, get, ref, action, body, *, legacy=False):
	"""Revise the thread summary, one turn or one specific receipt."""
	from smk.ledger import question_wire
	q = dict(get(ref) or {})
	if action == "picture" and q.get("last"):
		key = f"{ref}/{q['last']}"
		prompt = get(key)
		slots = prompt.get("_attachments", [])[:prompt.get("approval", 0)]
		paths = {p["path"] for p in body["pictures"] if isinstance(p, dict)}
		# Extra detail stays a separate picture event. Reattaching a choice revises its prompt.
		if paths & {p["path"] for p in slots}:
			action = "edit"
		elif paths and not legacy and key not in state.stored and q["turn"] == "author":
			# Invalidate stale decisions without rewriting unverified legacy siblings.
			if paths.intersection(question_wire.legacy_slots(state, ref, q["project_id"])):
				put[ref] = dict(q, revision=q["revision"] + 1)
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
	if action in ("merge", "unmerge", "split"):
		target = body.pop("_target", body.get("into"))
		put[f"{ref}/{action}/{_number(body)}"] = body
		for owner in dict.fromkeys([ref] + ([f"Q{target}"] if target else [])):
			summary = get(owner)
			put[owner] = dict(summary, revision=summary["revision"] + 1)
		return
	if action == "notice":	# a message of its own: the turn and the message an edit replaces stay
		q["revision"] = q.get("revision", 0) + 1
		put[f"{ref}/{action}/{body['key']}"] = dict(body, revision=q["revision"])
		put[ref] = q
		return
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
		if body.get("split_from") and not legacy and not body.get("imported"):
			question_wire.split_pictures(state, "Q%d" % body["split_from"], body)
	if action == "edit":
		if body.get("no_answer"):
			q.update(turn="answered", info=True)
		key = f"{ref}/{q['last']}"
		turn = dict(get(key))
		replacing = any(k in body for k in ("text", "default", "pictures", "no_answer", "proposed_answers"))
		if "_attachments" in turn:
			turn["pictures"] = turn.pop("_attachments")
		elif replacing and not legacy and key not in state.stored:
			review = question_wire.legacy_review(state, ref) if not body.get("no_answer") else {}
			if review:
				turn.update(approval=review["approval"], replace_pictures=True)
				if review.get("all_pictures"):
					turn["all_pictures"] = True
				if not body.get("replace_pictures"):
					history = question_wire._history(state, ref)
					turn["pictures"] = list(question_wire.effective_pictures(history, q["project_id"], review=True).values())
			elif turn.get("pictures"):
				turn["pictures"] = [] if body.get("replace_pictures") else list(question_wire.effective_pictures([turn], q["project_id"]).values())
		if "_default_id" in turn:
			turn["default"] = turn.pop("_default_id")
		if "proposed_answers" in turn and "proposed_answers" not in body:
			if body.get("no_answer"):
				turn.pop("proposed_answers")
			else:
				if "text" in body and turn["turn"] == "reopen" and not turn.get("text"):
					# As in replay.question_threads, a bare reopen repeats the turn before the answer.
					i, source = q["last"], turn
					while i > 1 and source["turn"] == "reopen" and not source.get("text"):
						i = max(1, i - 2)
						source = get(f"{ref}/{i}")
					turn["text"] = source.get("text", "")
				turn["proposed_answers"], turn["default"] = question_wire.edit_choices(
					turn, turn.get("default"), body.get("text"), body.get("default"))
		if body.get("no_answer"):	# the replayed message is this one, not the edit
			if not turn.get("no_answer") and turn["turn"] in ("add", "reopen"):
				turn["ask"] = True	# it asked the author before: an earlier answer is none to this message
			turn["no_answer"] = True
			turn["informed_at"] = body.get("ts")
		if body.get("ts") and ("text" in body or body.get("no_answer")):
			turn["edited_at"] = body["ts"]
		if replacing:
			turn["revision"] = q["revision"]
		for field in ("text", "default", "snap", "proposed_answers"):
			if field in body:
				turn[field] = body[field]
		if body.get("pictures") and turn.get("approval"):
			existing = [] if body.get("replace_pictures") else turn.get("pictures", [])
			pictures = {p if isinstance(p, str) else p["path"]: p for p in existing + body["pictures"]}
			turn["pictures"] = list(pictures.values())
			if body.get("replace_pictures"):
				turn["replace_pictures"] = True
			turn["revision"] = q["revision"]
		elif body.get("pictures"):
			# Keep the attachment order relative to intervening q-picture commands.
			put[f"{ref}/edit/{_number(body)}"] = {k: v for k, v in body.items() if k not in ("text", "title", "default")}
		if replacing:
			put[key] = turn
	elif action == "close":
		q["turn"] = "closed"
		put[f"{ref}/close/{_number(body)}"] = body
	elif action in TURNS:
		if action == "reopen" and not body.get("approval") and not body.get("no_answer") and "default" not in body:
			for i in range(q["last"], 0, -1):
				previous = get(f"{ref}/{i}")
				if previous.get("turn") not in ("add", "reply", "reopen") or not previous.get("text"):
					continue
				if not body.get("text") or q.get("chat") and body["text"] == previous["text"]:
					if "proposed_answers" in previous:
						body["proposed_answers"] = previous["proposed_answers"]
					else:
						body["proposed_answers"] = question_wire.proposals(previous["text"])
					body["default"] = previous.get("_default_id", previous.get("default"))
				break
		asks = not body.get("no_answer") and (action in ("add", "reopen") or (action == "reply" and body.get("ask")))
		q.pop("info", None)
		# as in replay.question_threads: a thread that only an answer made a conversation is a plain one again on a new prompt
		if action == "reopen" and q.get("chat") and "by_answer" not in q:
			q["by_answer"] = _only_answered(get, ref, q)	# a summary of an earlier kit does not say it
		if action == "reopen" and q.pop("by_answer", False):
			q["chat"] = False
		if action == "followup" or action == "reply" and body.get("ask"):
			q.pop("by_answer", None)
		if action == "answer" and body.get("stays") and not q.get("chat"):
			q["by_answer"] = True
		if body.get("no_answer"):
			q.update(turn="answered", info=True)
		elif asks:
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
			expected = body.pop("_prompt", None)
			if expected is not None and expected != f"{prompt}@{version}":
				raise KitError(f"{ref} prompt changed. Review the current question.")
			offered = get(prompt)
			root = body.pop("_root", None)
			if root:
				parent = get(f"Q{root}")
				put[f"Q{root}"] = dict(parent, revision=parent["revision"] + 1)
			if body.get("chosen") is not None:
				choices = {x["id"]: x["text"] for x in offered.get("proposed_answers", [])}
				if not expected or choices.get(body["chosen"]) != body["text"]:
					raise KitError("The answer does not match the selected proposal")
			if not body.get("imported"):
				if not legacy and (body.get("answer_id") or body.get("decision")):
					question_wire.verify_decision(state, prompt, q, offered, body)
				body.update(prompt=f"{prompt}@{version}", tracked=bool(body.get("answer_id")))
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
	if "agent" not in run:
		raise KitError("A new run requires an agent name")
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


def command(state, events, *, staged=False, legacy=False):
	"""Convert one command into a revision. Only historical v1 conversion stages events without live file checks."""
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
				_question(state, put, get, ref, action, body, legacy=legacy and staged)
			elif action == "send":
				put[ref] = body
			else:
				put[ref + "/receipt"] = dict(body, delivery=action)
	meta = {k: first[k] for k in ("kit", "fence", "batch", "date", "req") if first.get(k) is not None}	# req: the SMK server's request id (a retry is never saved twice)
	if staged:
		return dict(v=2, n=state.n + 1, by=first.get("session") or "unknown", project=first.get("project_id") or "home",
		            ts=first.get("ts") or first.get("date") or "unknown", op=first["event"], put=put, **meta)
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


def facts(state, made=None):
	"""Project current records into the structured facts consumed by the existing views. MADE = a dict which one reader keeps: facts whose
	records are still the same objects are taken from its last call, so only changed records cost anything. Nobody may change those."""
	names, values = host.project_names(), state.values
	token = names and dict(vars(names))
	old = made["rows"] if made and made["token"] == token else {}
	rows, new = [], {}
	for key, value in values.items():
		needs = _needs(values, key, value) if made is not None else None
		hit = old.get(key) if needs else None
		if hit and hit[0] == state.versions.get(key) and len(hit[1]) == len(needs) and all(map(operator.is_, hit[1], needs)):
			found = hit[2]
		else:
			found = [_placed(fact, values, names) for fact in _of_record(state, key, value)]
		if needs:
			new[key] = state.versions.get(key), needs, found
		rows.extend(found)
	if made is not None:
		made.update(token=token, rows=new)
	rows.sort(key=operator.itemgetter(0))
	return [fact for _, fact in rows]


def _needs(values, key, value):
	"""The records which the facts of the record KEY are made of; None when they cannot be told from its key."""
	head, _, sub = key.partition("/")
	if head[:1] == "R":
		if sub != "usage" or not isinstance(value, dict):
			return (value,)
		run = values.get(head)
		return (value, run, *(values.get("T%s" % task) for task in (run or {}).get("tasks", ())))
	if head[:1] == "Q" and sub.split("/")[0] in ("picture", "edit", "merge"):	# these look at other turns or at the stored form
		return None
	return value, values.get(head)


def _placed(fact, values, names):
	"""(order, FACT with its present project)."""
	order = fact.pop("order", None) or [0, 0]
	# Stored lines keep their old spelling; every reader gets the listed name.
	if names and isinstance(fact.get("project"), str):
		fact["project"] = names.read(fact["project"], fact.get("project_id"))
	# A prior status or answer must not undo a later project assignment.
	prefix = KINDS.get(fact["kind"])
	current = values.get(prefix + str(fact["id"]), {}) if prefix in ("T", "Q") else {}
	fact["project_id"] = current.get("project_id", fact.get("project_id", "home"))
	return order, fact


def _of_record(state, key, value):
	"""The facts of one record."""
	head, _, sub = key.partition("/")
	if key.startswith("next/"):
		kind = next(k for k, v in KINDS.items() if v == key[-1])
		return [dict(kind=kind, id=0, event="watermark", max_id=value - 1)]
	if key.startswith("R:") and key.endswith("/usage") and value.get("charged", True):
		return list(allocations(state.values[key[:-6]], value))
	if head.startswith("P:"):
		return [dict(value, kind="push", id=0, event="push")]
	if not re.fullmatch("[TQM][0-9]+", head) or sub in ("progress", "body") or sub.startswith(("correction/", "assessment/")):
		return []
	out = []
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
			return []
		if action in ("picture", "edit") and data.get("_attachments"):
			from smk.ledger import question_wire
			data = question_wire.picture_change(state, head, data)
		if action == "merge" and key in state.stored:
			data["_edge"] = key
		if head in state.values:
			data["thread_revision"] = state.values[head]["revision"]
		if sub.isdigit():
			action = data.pop("turn")
			if data.get("side") == "master" and key in state.versions:
				data["_prompt"] = f"{key}@{state.versions[key]}"
			if data.get("_default_id") and data["_default_id"] != "default":
				data["default"] = "(" + data["_default_id"] + ") " + data["default"]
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


def stage_charges(state, run, usage, put, size, saved, stamp, projected=None):
	"""Allocate only previously uncharged measurements and retain independent size corrections. PROJECTED: all facts of STATE, when they are there already."""
	from smk.ledger import format
	tasks, run_id = run["tasks"], run.get("run_id")
	missing = [n for n in tasks if f"T{n}" not in state.values]
	if missing:
		print(f"WARNING: no such task {missing}. Usage remains unallocated.", file=sys.stderr)
		return
	owners = [state.values[f"T{n}"].get("project_id", "home") for n in tasks]
	evs = facts(state) if projected is None else list(projected)
	fields = [k for k in ("tokens", "seconds") if k in usage and
	          (usage.get("charged") is False or k in usage.get("unallocated", ()))]
	duplicates = format.tasks_with_agent_tokens(tasks, run["agent"], evs, run_id) if "tokens" in fields else []
	if duplicates:
		if saved is not None:
			saved["duplicate_tasks"] = duplicates
		fields = []
	if fields:
		usage.pop("charged", None)
		usage.pop("unallocated", None)
		for key, value in dict(stamp, order=[state.n + 1, 0], date=stamp["ts"][:10]).items():
			usage.setdefault(key, value)
		if any(p != run["project_id"] for p in owners):
			usage["owners"] = owners
		if saved is not None:
			charges = list(allocations(run, usage))
			for ev in charges:
				for k in ("tokens", "seconds"):
					if k not in fields:
						ev.pop(k, None)
			saved.update(tokens=charges, events=evs)
	if size and not any(e.get("event") == "size" and e.get("run_id") == run_id and run_id and
	                    all(e.get(k, 0) == size.get(k, 0) for k in ("files", "plus", "minus", "assets")) for e in evs):
		ev = dict(stamp, kind="t", id=tasks[0], event="size", agent=run["agent"], run_id=run_id,
		          project_id=owners[0], date=stamp["ts"][:10], **size)
		put.update(command(state, [ev], staged=True)["put"])
		if saved is not None:
			saved["size"] = ev
