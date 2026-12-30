"""Question value validation and the command-to-record boundary."""
import os
import re

from smk.base import versions
from smk.base.choices import own_words
from smk.base.errors import KitError


def picture_change(state, ref, row):
	"""An edited review retains its message order, but its newer pins supersede intervening picture events."""
	if not row.get("_attachments"):
		return row
	for number in range(state.values.get(ref, {}).get("last", 0), 0, -1):
		key = f"{ref}/{number}"
		turn = state.values.get(key, {})
		if turn.get("order", []) > row["order"]:
			continue
		if turn.get("approval") and state.versions.get(key, 0) > row["order"][0]:
			slots = {item["path"] for item in turn.get("_attachments", [])[:turn["approval"]]}
			items = [item for item in row["_attachments"] if item["path"] not in slots]
			return dict(row, _attachments=items, pictures=[item["path"] for item in items])
		break
	return row


def _history(state, ref):
	"""Only turns and picture changes of this question, in creation order."""
	events = []
	for key in state.values:
		if key.startswith(ref + "/"):
			part = key.split("/")[1]
			if part in ("picture", "edit") or part.isdigit() and key.count("/") == 1:
				row = state.values[key]
				if part in ("picture", "edit"):
					row = picture_change(state, ref, row)
				events.append(dict(row, id=int(ref[1:]), kind="q", event=row.get("turn", part)))
	return sorted(events, key=lambda e: e.get("order", [0, 0]))


def legacy_review(state, ref):
	"""Legacy reopens inherit the original approval unless the conversation switched to plain questions."""
	from smk.ledger import item_facts
	first = state.values.get(ref + "/1", {})
	if first.get("approval") and int(ref[1:]) not in item_facts.plain_approvals(_history(state, ref)):
		return first
	return {}


def _review_prompt(state, prompt, offered):
	"""Use the same inherited review for live decisions and structural replay."""
	if "schema" not in offered and prompt not in state.stored and (offered.get("turn") == "reopen" or offered.get("ask")):
		return legacy_review(state, prompt.partition("/")[0])
	return offered


def check_answer(state, key, answer):
	"""Tie the answer to the version visible at that point in replay."""
	prompt, _, version = answer["prompt"].partition("@")
	offered = state.values.get(prompt, {})
	if (prompt.split("/")[0] != key.split("/")[0] or str(state.versions.get(prompt)) != version
	        or offered.get("side") != "master"):
		raise KitError("Prompt version mismatch for " + key)
	if answer["chosen"] is not None and not any(
	        opt.get("id") == answer["chosen"] and opt.get("text") == answer["text"] for opt in offered.get("proposed_answers", [])):
		raise KitError("Incorrect or missing proposed answer for " + key)
	approval = _review_prompt(state, prompt, offered).get("approval")
	if answer.get("decision") and not approval:
		raise KitError("The prompt is not a picture review")
	if approval and not answer.get("decision"):
		raise KitError("Missing picture decision for " + key)


def _picture_slots(events, root, reader, review):
	"""Group equivalent paths before opening files. Only an attachment replaces earlier evidence."""
	start = max((i for i, ev in enumerate(events) if ev.get("replace_pictures")), default=0)
	slots = {}
	for ev in events[start:]:
		if "_attachments" in ev:
			for item in ev["_attachments"]:
				slots[item["path"]] = item
		elif ev.get("pictures"):
			snap = {row["p"]: row for row in ev.get("snap") or ()}
			for path in ev["pictures"]:
				try:
					name = reader._relative(root, reader._scoped_path(root, path))
				except ValueError as exc:
					raise KitError("Original picture unavailable. Attach it again.") from exc
				slots[name] = snap.get(name) or snap.get(path)
		if review and "_attachments" not in ev and (ev.get("event") == "reopen" or ev.get("ask")):
			# An inherited snapshot can supply missing evidence but cannot bless a changed original.
			for row in ev.get("snap") or ():
				name = row["p"]
				if name in slots:
					old = slots[name]
					if old is None:
						slots[name] = row
					elif "sha256" not in old and (old.get("s"), old.get("h")) != (row["s"], row["h"]):
						slots[name] = {}	# conflicting snapshots require an explicit reattachment
	return slots


def legacy_slots(state, ref, project):
	"""Identify the inherited choices of an untagged prompt without opening a file."""
	from smk.ledger import access, chat, host, question_pictures
	count = legacy_review(state, ref).get("approval")
	if not count:
		return []
	reader = access.for_host(question_pictures, host)
	return list(_picture_slots(_history(state, ref), chat.picture_root(project), reader, True))[:count]


def _verified_picture(root, reader, path, saved, review):
	"""Compare the selected bytes with a full pin or the legacy snapshot, never a fresh snapshot."""
	try:
		item = reader.attachment(root, path)
	except (OSError, ValueError) as exc:
		raise KitError("Original picture unavailable. Attach it again.") from exc
	if saved and "sha256" in saved:
		if item["bytes"] != saved["bytes"] or item["sha256"] != saved["sha256"]:
			raise KitError("Picture changed. Attach it again.")
	elif saved and re.fullmatch("[0-9a-f]{20}", saved.get("h", "")):
		if item["bytes"] != saved["s"] or item["sha256"][:20] != saved["h"]:
			raise KitError("Original picture changed. Attach it again.")
	elif review or saved:
		raise KitError("No verifiable picture snapshot. Attach it again before approval.")
	return item


def verify_decision(state, prompt, q, offered, body):
	"""Check approved bytes while still holding the writer lock."""
	review = _review_prompt(state, prompt, offered)
	decision = body.get("decision") or {}
	if not review.get("approval"):
		if decision:
			raise KitError("The prompt is not a picture review")
		return
	if not decision:
		raise KitError("An explicit picture decision is required")
	if decision["action"] != "approve":
		return
	from smk.ledger import access, chat, host, question_pictures
	root = chat.picture_root(q["project_id"])
	reader = access.for_host(question_pictures, host)
	events = [offered] if "_attachments" in offered else _history(state, prompt.partition("/")[0])
	slots = _picture_slots(events, root, reader, True)
	paths = list(slots)[:review["approval"]]
	names = [os.path.basename(path) for path in paths]
	if len(paths) != review["approval"]:
		raise KitError("Missing review pictures. Attach them again.")
	if review.get("all_pictures"):
		if decision.get("pictures") != names:
			raise KitError("Review the current pictures again")
	else:
		option = decision.get("option")
		if option not in list("ABC"[:len(paths)]) or decision.get("picture") != names["ABC".index(option)]:
			raise KitError("Review the current picture again")
		paths = [paths["ABC".index(option)]]
	for path in paths:
		_verified_picture(root, reader, path, slots[path], True)


def effective_pictures(events, project, *, review=False):
	"""Keep full pins even for missing files. Upgrade only surviving legacy paths."""
	if not any(ev.get("pictures") for ev in events):
		return {}
	from smk.ledger import access, chat, host, question_pictures
	root = chat.picture_root(project)
	reader = access.for_host(question_pictures, host)
	slots = _picture_slots(events, root, reader, review)
	for path, saved in slots.items():
		if not saved or "sha256" not in saved:
			slots[path] = _verified_picture(root, reader, path, saved, review)
	return slots


def split_pictures(state, ref, body):
	"""Freeze the old evidence without carrying any live answer links to the new question."""
	slots = effective_pictures(_history(state, ref), body["project_id"])
	if slots:
		body["pictures"] = [{k: v for k, v in item.items() if k != "answer"} for item in slots.values()]
		other = [row for row in body.get("snap", ()) if row["p"] not in slots]
		body["snap"] = [dict(p=p["path"], s=p["bytes"], h=p["sha256"][:20]) for p in slots.values()]
		body["snap"].extend(other)


def pin_review(event, old):
	"""Carry the effective approval slots and their original digests onto a new asking turn."""
	if event["event"] != "reopen" and not (event["event"] == "reply" and event.get("ask")):
		return
	first = next((ev for ev in old if ev["event"] == "add" and ev.get("approval")), None)
	if not first or event.get("no_answer"):
		return
	from smk.ledger import item_facts
	if int(event["id"]) in item_facts.plain_approvals(old + [event]):
		return
	latest = dict(event, _attachments=event.get("pictures", []))
	attached = effective_pictures(old + [latest], event["project_id"], review=True)
	event.update(approval=first["approval"], pictures=list(attached.values()))
	if first.get("all_pictures"):
		event["all_pictures"] = True


def picture_snapshot(d, old):
	"""Pictures the question has when event D is written (path, size, content hash); None when they cannot be listed."""
	try:
		n = d.get("id")
		if not str(n).isdigit():
			return None
		from smk.ledger import access, chat, host, replay
		events = old + [d]
		thread = replay.question_threads(events).get(int(n))
		text = "\n".join(m["text"] for m in thread["messages"]) if thread else str(d.get("text") or "")
		attached = []
		for ev in events:
			if ev.get("replace_pictures"):
				attached = []
			attached += [p for p in ev.get("pictures") or () if isinstance(p, str)]
		key = d.get("project_id") or "home"
		root = chat.picture_root(key)
		from smk.ledger import question_pictures
		pictures = access.for_host(question_pictures, host)
		return pictures.snapshot(root, text, attached, pictures.recorded(root, events))
	except Exception:
		return None


def proposals(text):
	"""Accept existing labelled command input once, before writing. Use explicit data for ambiguous labels."""
	masked = own_words(text, keep_positions=True)
	matches = list(re.finditer(r"(?<!\w)\(([a-z])\)(?=[ \t]+\S)", masked, re.I))
	rows = []
	for i, match in enumerate(matches):
		end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
		# Legacy command labels end at a newline. Explicit proposed_answers have no such limit.
		body = text[match.end():end].partition("\n")[0].strip()
		if i + 1 < len(matches):
			body = body.removesuffix(";").rstrip()
		rows.append({"id": match[1].lower(), "text": body})
	return rows


def edit_choices(turn, choice, text, default):
	"""Resolve the same edited offer for the CLI preview and the locked writer."""
	old = options = turn["proposed_answers"]
	if text is not None and (not old or old == proposals(turn.get("text", ""))):
		options = proposals(text)
	if default is None and choice:
		selected = next(item for item in old if item["id"] == choice)
		# A reused letter may have different words. Omission keeps the old answer.
		default = choice if selected in options else f"({choice}) " + selected["text"]
	return options, default


def prepare(name, value):
	"""Store options and references on the turn that owns them."""
	if name == "Q8":
		value.setdefault("project", "")
	if name != "Q8/1":
		return
	if "task" in value:
		ids = value["task"]
		value["task"] = ",".join(map(str, ids)) if isinstance(ids, list) else str(ids)
	if value.get("tracked"):
		value.setdefault("chosen", None)
	if value.get("side") != "master":
		return
	value.setdefault("text", "")
	default = value.pop("default", None)
	if value.get("approval"):
		if default:
			raise KitError("Picture review requires an explicit decision")
		return
	if "proposed_answers" not in value:
		value["proposed_answers"] = proposals(value["text"])
	options = value["proposed_answers"]
	if not isinstance(options, list):
		raise KitError("Expected proposed_answers array")
	if default:
		options = value["proposed_answers"] = list(options)
		for item in options:
			versions.check(item, "id:s text:s")
		key = default.strip("()")
		if len(key) == 1 and not any(x["id"] == key for x in options):
			key = key.lower()
		label = re.match(r"^\(([a-z])\) ", default)
		if label and any(x["id"] == label[1] and x["text"].rstrip(";,.") == default[label.end():].rstrip(";,.") for x in options):
			key = label[1]
		if not any(opt["id"] == key for opt in options):
			key = next((opt["id"] for opt in options if opt["text"] == default), None)
			if key is None:
				key = "default"
				# An id named default may be an explicit answer. Only new free text replaces it.
				index = next((i for i, opt in enumerate(options) if opt["id"] == key), len(options))
				options[index:index + 1] = [dict(id=key, text=default)]
		value["default"] = key


def validate(name, v):
	"""Reject invalid options, attachments and actions before publishing or replay."""
	if name == "Q8" and (v["last"] < 1 or v["revision"] < 1 or v["starter"] not in ("master", "author")
	                     or v["turn"] not in ("master", "author", "answered", "closed")):
		raise KitError("Invalid question state")
	if name == "Q8/1":
		valid = {"master": ("add", "reply", "reopen", "superseded"), "author": ("ask", "answer", "followup")}
		if v["turn"] not in valid.get(v["side"], ()) or v["revision"] < 1:
			raise KitError("Invalid question turn")
		if ("proposed_answers" in v or "default" in v) and v["side"] != "master":
			raise KitError("Only a master turn can offer answers")
		if v.get("chosen") is not None and not v.get("tracked"):
			raise KitError("A selected option needs a tracked answer")
		if "task" in v and not re.fullmatch("[1-9][0-9]*(,[1-9][0-9]*)*", v["task"]):
			raise KitError("Invalid task numbers")
		if v.get("tracked") and (v["turn"] != "answer" or not v.get("answer_id")
		        or not {"answer_title", "answer_tasks", "chosen"} <= v.keys()
		        or not re.fullmatch("Q[1-9][0-9]*/[1-9][0-9]*@[1-9][0-9]*", v.get("prompt", ""))):
			raise KitError("Incomplete tracked answer")
		if "decision" in v:
			d = v["decision"]
			versions.check(d, "action:s note:s option?:s picture?:s pictures?:[s]")
			if v.get("chosen") is not None or not (
			        d["action"] == "redo" and d["note"].strip() and len(d) == 2 or
			        d["action"] == "approve" and (set(d) == {"action", "note", "pictures"} and d["pictures"] or
			        set(d) == {"action", "note", "option", "picture"} and d["option"] in ("A", "B", "C"))):
				raise KitError("Invalid picture decision")
		for item in v.get("history", []):
			versions.check(item, "from:i side:s time:s text:s")
		if "approval" in v and (not 1 <= v["approval"] <= min(3, len(v.get("pictures", []))) or "default" in v or "proposed_answers" in v):
			raise KitError("Invalid picture approval")
	ids = set()
	for item in v.get("proposed_answers", []):
		versions.check(item, "id:s text:s")
		if (not item["id"].strip() or not item["id"].isprintable() or item["id"] in ids or not item["text"].strip()
		        or "\x00" in item["text"] or "\r" in item["text"] or len(item["text"].encode("utf-16-le")) > 8000):
			raise KitError("Duplicate, blank or unsendable proposed answer")
		ids.add(item["id"])
	if v.get("default") is not None and v["default"] not in ids:
		raise KitError("Unknown default answer")
	for item in v.get("pictures", []):
		versions.check(item, "path:s bytes:i sha256:s caption?:s answer?:s")
		if item["bytes"] < 0 or not re.fullmatch("[0-9a-f]{64}", item["sha256"]) or "answer" in item and item["answer"] not in ids:
			raise KitError("Invalid picture")
	for item in v.get("snap", []):
		versions.check(item, "p:s s:i h:s")
	for action in v.get("actions", []):
		versions.check(action, "id:s label:s path:s sha256:s args:[s]")
		if not re.fullmatch("[0-9a-f]{64}", action["sha256"]):
			raise KitError("Invalid script digest")
	if name == "Q8/script_result/10.0" and v["status"] not in ("done", "failed"):
		raise KitError("Expected a terminal script result")


def project(value):
	"""Expose the data needed by existing views alongside the exact choices."""
	if isinstance(value.get("task"), str):
		ids = [int(n) for n in value["task"].split(",")]
		value["task"] = ids[0] if len(ids) == 1 else ids
	if "pictures" in value:
		value["_attachments"] = value["pictures"]
		value["pictures"] = [item["path"] for item in value["_attachments"]]
	if "default" in value:
		key = value["_default_id"] = value["default"]
		value["default"] = next((x["text"] for x in value.get("proposed_answers", ()) if x["id"] == key), None)
