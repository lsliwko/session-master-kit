"""Replay of the events into question threads and the markdown blocks of open and closed items."""
import json
import re
import time
from smk.base.errors import KitError
from smk.base import reuse, timefmt
from smk.ledger import host, store, entries, format, timing, token_sums, item_facts
from smk.ledger.entries import _with_topic
from smk.ledger.item_facts import _answer_records, continuous_questions  # noqa: F401
from smk.ledger.merge_view import _follow_merge, _link_lines, _merged_threads
from smk.ledger.statuses import PRERELEASE_STATUS, POSTRELEASE_STATUS, WAIT_STATUS, is_paused, is_prerelease, is_postrelease, wait_reason, is_held


def question_threads(events):
	"""Return messages, topic and turn by Q number. Edits advance the revision without adding a message."""
	threads, raw_answers, legacy_prompts = {}, {}, {}
	answers = _answer_records(events)
	projects = host.up("PROJECTS")	# once: the lookup through the host is too slow for every event
	for order, ev in enumerate(events):
		if ev.get("kind") != "q" or not str(ev.get("id")).isdigit():
			continue
		n, action = int(ev["id"]), ev.get("event")
		if action in ("add", "ask") and n not in threads:
			if ev.get("raw_closed") and ev.get("raw"):
				raw_answers[n] = entries._question_text(ev["raw"], "Answer")
			threads[n] = {"starter": "author" if action == "ask" else "master", "chat": action == "ask", "messages": [], "approval": bool(ev.get("approval")),
			              "title": ev.get("title", ""), "project": ev.get("project"), "topic": ev.get("topic", ""), "revision": 0}
			if ev.get("split_from"):	# the conversation copied from the question it was split off
				threads[n]["split_from"] = ev["split_from"]
				threads[n]["messages"] = [dict(m, copied=True) for m in ev.get("history") or ()]
		elif n not in threads:
			continue
		elif action == "split":	# a link only
			threads[n].setdefault("split_into", []).append(ev.get("new"))
			continue
		elif action == "script_result":	# a line of its own: no turn, no revision
			threads[n].setdefault("script_lines", []).append({"side": "script", "time": ev.get("ts", ""), "text": ev.get("text", "")})
			continue
		elif action in ("handled", "asked", "merge", "notice"):
			item_facts.aside(threads[n], ev, order)
			continue
		elif action not in ("set", "edit", "reply", "followup", "answer", "superseded", "reopen", "close", "continuous"):
			continue
		thread = threads[n]
		if projects:
			thread["project_id"] = ev.get("project_id", "home")
		if action in ("reply", "set", "edit") and ev.get("project"):
			thread["project"] = ev["project"]
		if action == "set" and "topic" in ev:
			thread["topic"] = ev["topic"]
		if action == "set" and "title" in ev:
			thread["title"] = ev["title"]
		thread["revision"] = ev.get("thread_revision", thread["revision"] + 1)
		if action == "edit" and ev.get("no_answer"):	# the open message now only informs: a new one to read
			informs = item_facts.turns(thread)[-1]
			if thread["turn"] == "author":	# it asked until now: the author never answered that
				informs["asks"] = True
			informs["informs"] = True
			thread.update(turn="answered", info=True, master_replied=True, reply_order=order,
			              status_at=ev.get("ts") or thread.get("status_at", ""), master_revision=ev.get("revision", thread["revision"]))
		if action == "edit":
			if "title" in ev:
				thread["title"] = ev["title"]
			if "text" in ev:
				item_facts.turns(thread)[-1]["text"] = ev["text"]
				item_facts.edited(thread)
			if "text" in ev or ev.get("no_answer"):
				thread["edited_at"] = ev.get("ts") or thread.get("edited_at", "")
			continue
		if action == "set":
			continue
		if action == "continuous":
			thread["continuous"] = ev.get("continuous") is True
			continue
		# A master response can also ask the author to choose, and a question the master opened is a master message too.
		# Reopening the old prompt alone isn't a new reply. A master message after a master message doesn't take an earlier reply away.
		if not item_facts.closes(ev):	# a close is no message: a question the master replied to stays replied to
			thread["master_replied"] = action in ("reply", "add") or ev.get("no_answer") is True or (
				action == "reopen" and bool(ev.get("text")) and not thread.get("closure")
				and (item_facts.turns(thread)[-1]["side"] == "author" or thread["turn"] != "closed" and thread.get("master_replied", False)))
		stamp = ev.get("ts") if not ev.get("imported") else None
		thread["status_at"] = ev.get("informed_at") or stamp or ev.get("asked") or ev.get("date") or thread.get("status_at", "")	# the last status change
		thread.pop("closure", None)	# a later event ends an earlier closure; only an explicit `closure` key on a close or answer event sets it (never read from text)
		thread.pop("closure_days", None)
		if item_facts.closes(ev):
			thread.pop("continuous", None)	# the flag of an older ledger ends with a close
		if action == "close":	# `info` stays: such a question is reopened like a conversation
			thread["turn"] = "closed"
			if ev.get("closure"):
				thread["closure"], thread["closing_text"] = ev["closure"], ev.get("text", "")
			if ev.get("days"):
				thread["closure_days"] = ev["days"]
			continue
		side = "master" if action in ("add", "reply", "reopen", "superseded") else "author"
		text = ev.get("text", "")
		if action == "answer" and n in raw_answers:
			text = raw_answers.pop(n) or text
		elif action == "reopen" and not text:
			text = item_facts.turns(thread)[-2:][0]["text"]
		elif action == "superseded":
			text = "Superseded by Q%s" % ev.get("by")
			thread["superseded_by"] = ev.get("by")
		thread.pop("info", None)
		thread["edited_at"] = ev.get("edited_at", "")	# of this message
		if item_facts.asked(ev):	# acts on the earlier answers, like `_answer_records`
			for old in thread["messages"]:
				if "handled" in old:
					old["reopened"] = True
		message = {"side": side, "time": stamp or ev.get("asked") or ev.get("date") or "", "text": text}
		if side == "master" and "_prompt" in ev and "proposed_answers" not in ev and "_attachments" not in ev:
			legacy_prompts[n] = ev["_prompt"]
		elif side == "master" and "_prompt" in ev:
			legacy_prompts.pop(n, None)
			thread.update(prompt=ev["_prompt"], proposed_answers=ev.get("proposed_answers", []), default=ev.get("_default_id"))
			message.update(proposed_answers=thread["proposed_answers"])
		if side == "master" and item_facts.asked(ev):
			message["asks"] = True
		if side == "master" and ev.get("no_answer"):
			message["informs"] = True
		if action == "answer" and ev.get("answer_id") in answers:
			state = answers[ev["answer_id"]]
			message["handled"] = bool(state.get("handled_by"))
			if message["handled"]:
				message.update(handled_by=state["handled_by"], handled_at=state["handled_at"])
		if ev.get("decision"):
			message["decision"] = ev["decision"]
		if action == "answer" and ev.get("closure"):
			message["closure"] = thread["closure"] = ev["closure"]
			thread["closing_text"] = text  # read by q-show
		if action == "superseded":
			message["superseded"] = True
		if action == "followup" and thread["starter"] == "master":
			message["followup"] = True	# talk about the question, not a decision
		thread["messages"].append(message)
		thread["master_order"] = order if side == "master" else thread.get("master_order", -1)
		item_facts.written(thread, message, ev.get("revision", thread["revision"]))
		if side == "author" and not ev.get("closure"):	# smk.ledger.seen
			thread.setdefault("author_marks", []).append((ev.get("revision", thread["revision"]), len(thread["messages"]) - 1))
		if side == "master" and action != "superseded":
			thread["master_revision"] = ev.get("revision", thread["revision"])
		if action == "reopen" and thread.pop("by_answer", False):
			thread["chat"] = False	# the answer alone had made it a conversation: a new prompt is a plain one again
		if action == "followup" or action == "reply" and ev.get("ask"):
			thread.pop("by_answer", None)
		if action == "answer" and ev.get("stays") and not thread["chat"]:
			thread["by_answer"] = True
		if ev.get("no_answer") and side == "master":
			thread.update(turn="answered", info=True, reply_order=order)
		elif item_facts._asks_author(ev) or action in ("add", "reopen"):
			thread["turn"] = "author"
		elif action in ("ask", "followup") or (action == "answer" and (thread["chat"] or ev.get("stays"))):
			thread["turn"] = "master"
			thread["chat"] = True	# the author wrote a follow-up: from here the master replies, as on a question of the author
		elif action == "reply":
			thread["turn"] = "answered"
			thread["reply_order"] = order
		else:
			thread["turn"] = "closed"
	for thread in threads.values():	# older ledgers: a closed question that was flagged continuous reads as answered until it is closed again
		if thread.get("continuous") and thread.get("turn") == "closed":
			thread["turn"] = "answered"
	for n in item_facts.plain_approvals(events) & threads.keys():
		threads[n]["approval"] = False
	_merged_threads(threads, events)
	for n, prompt in legacy_prompts.items():
		if threads[n].get("merge"):
			threads[n]["prompt"] = prompt
	return threads

def _transcript(thread):
	"""Indent even field-like message lines so they cannot change the Markdown structure."""
	return "- Conversation:\n" + "".join("  %s %s\n    %s\n" % (
		m["side"].title(), m["time"], entries._message_lines(m["text"], "    ")) for m in thread["messages"])

def _with_question_fields(block, fields):
	"""Apply only supplied title, project, prompt and default fields to a question view."""
	if "title" in fields:
		block = f"### Q{q_num(block)} | {fields['title']}\n" + block.partition("\n")[2]
	if "project" in fields:
		block = entries._with_project(block, fields["project"])
	if "text" in fields:
		line = "- Question: " + entries._message_lines(fields["text"])
		block, replaced = re.subn(r"(?m)^- Question:.*(?:\n[ \t].*)*", lambda m: line, block, count=1)
		if not replaced:
			block = item_facts._insert_after_status(block, [line])
	if "default" in fields:
		line = "- Default (OK =): " + entries._message_lines(fields["default"]) + "\n" if fields["default"] else ""
		block, replaced = re.subn(r"(?m)^- Default \(OK =\):.*(?:\n[ \t].*)*\n?", lambda m: line, block, count=1)
		if line and not replaced:
			with_default = block.replace("\n- Status:", "\n" + line + "- Status:", 1)
			block = with_default if with_default != block else block + line
	return block


def _set_prompt_default(ev, default):
	"""Save a single-line default, expanding an option letter against the new prompt."""
	if default:
		default = default.strip()
		if len(default.splitlines()) > 1 or "\0" in default:
			raise KitError("Use a single line for --default")
		key = default.strip("()").lower()
		options = host.up("q_options")(ev["text"])
		ev["default"] = f"({key}) " + " ".join(options[key].splitlines()) if key in options else default


def _new_prompt(block, ev, date):
	"""Apply the reopened prompt and default and update when it was last asked."""
	if not ev.get("text"):
		return block
	block = _with_question_fields(block, {"text": ev["text"], "default": ev.get("default")})
	return re.sub(r"(?m)^- Asked: (\S+) \(last: \S+\)$", lambda m: f"- Asked: {m[1]} (last: {date})", block)


def ledger_replay(kind, events, waits=None, active_waits=None, dependencies=None, announced=None, author=None, threads=None, *, checks_only=False):
	"""(open blocks by id, closed blocks in closing order) of one kind, the same markdown entries the commands used to write.
	WAITS (a dict) receives {task number: (numbers it waits for, note, date)} of the open tasks with a t-block wait, free or not.
	ACTIVE_WAITS receives the unmet references and open questions for each task the wait currently blocks.
	DEPENDENCIES receives the current stored waits, including paused and satisfied waits. ANNOUNCED receives their released task IDs.
	AUTHOR receives the author-started conversations outside the open queue.
	CHECKS_ONLY: of tasks, only what a check under the lock reads: the open blocks without the lines a list adds, WAITS, DEPENDENCIES and ANNOUNCED."""
	# Task waits also depend on time, running jobs and the installed version.
	if kind == "q" and isinstance(events, store._AnswerEvents) and all(
	        arg is None for arg in (waits, active_waits, dependencies, announced, author, threads)):
		if events.questions is None:
			events.questions = _replay(kind, events)
		return events.questions
	return _replay(kind, events, waits, active_waits, dependencies, announced, author, threads, checks_only=checks_only and kind == "t")


def _replay(kind, events, waits=None, active_waits=None, dependencies=None, announced=None, author=None, threads=None, *, question_view=None, checks_only=False,
            numbers_only=False, closings=None):
	"""A paired refresh can supply its own question replay for task dependency checks. NUMBERS_ONLY: only the references of the open
	questions, without their facts, conversations and links. CLOSINGS (a dict) receives {number: the event that closed it, None for a merge}."""
	blocks, base, state, closed, rawc = {}, {}, {}, {}, set()
	author_ids = set()
	info_ids = set()	# of these: the questions which are there only because they are for information
	waiting = set()	# answered questions which are not closed yet
	actions_done = {}
	waits = {} if waits is None else waits
	have_answer = set()	# the questions answered since they were last asked
	for ev in events:
		if kind == "t" and ev.get("kind") == "q":
			if ev.get("event") == "answer" and not ev.get("closure"):
				have_answer.add(int(ev["id"]))
			elif ev.get("event") == "followup" or item_facts.asked(ev):	# an old reopen record has no text
				have_answer.discard(int(ev["id"]))
		if kind == "t" and ev.get("kind") == "q" and (item_facts._asks_author(ev) or ev.get("ask") and ev.get("no_answer")):
			ref = "Q%s" % ev.get("id")
			for tid, (refs, _, _) in waits.items():
				if ref in refs:
					if tid in ev.get("skip_tasks", ()):
						refs.remove(ref)
					elif announced is not None:
						announced.discard(tid)
		if kind == "t" and ev.get("event") == "merge" and ev.get("kind") == "q" and not ev.get("_edge"):
			_follow_merge(waits, int(ev["id"]), int(ev["into"]), have_answer)
		if ev.get("event") == "watermark" or ev.get("kind") != kind:
			continue
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		d = ev.get("date") or str(ev.get("ts", ""))[:10]
		if kind == "q" and n in info_ids and (e == "followup" or e in ("reply", "reopen") and item_facts._asks_author(ev)):
			info_ids.discard(n)
			if e != "followup":	# a plain question of the master again
				author_ids.discard(n)
				if n in closed:
					del closed[n]
					blocks[n] = _raw_open_form(kind, base[n])
				blocks[n] = _new_prompt(blocks[n], ev, d)
				state[n] = "open"
				continue
		if kind == "q" and ev.get("no_answer") and e in ("reply", "reopen", "edit") and n in blocks:
			if n not in author_ids:
				author_ids.add(n)
				info_ids.add(n)
				if n in closed:
					del closed[n]
					blocks[n] = _raw_open_form(kind, base[n])
			state[n] = "chat"
			if e != "reply":
				blocks[n] = _with_question_fields(blocks[n], dict({k: ev[k] for k in ("title", "text") if k in ev}, default=None))
			if ev.get("project"):
				blocks[n] = entries._with_project(blocks[n], ev["project"])
			continue
		if kind == "q" and e == "answer" and ev.get("stays"):
			waiting.add(n)
		if kind == "t" and "on" in ev:
			actions_done.pop(n, None)
		if kind == "q" and e == "ask" and n not in blocks:
			author_ids.add(n)
			state[n] = "chat"
			blocks[n] = entries._q_block(n, ev.get("title", ""), d, "-", "-", ev.get("text", ""), None, ev.get("project"), pictures=ev.get("pictures"), topic=ev.get("topic"))
		elif e == "add":
			if n in blocks:
				continue
			if kind == "q":
				blocks[n] = entries._q_block(n, ev.get("title", ""), ev.get("asked") or d, ev.get("board", "-"), ev.get("where", "-"), ev.get("text", ""), ev.get("default"), ev.get("project"), ev.get("task"), ev.get("pictures"), ev.get("topic"), ev.get("approval"), ev.get("all_pictures"))
			else:
				blocks[n] = entries._t_block(n, ev.get("title", ""), ev.get("added") or d, ev.get("source", "user"), ev.get("text", ""))
				if ev.get("on"):
					waits[n] = (list(ev["on"]), "", d)
			state[n] = "open"
			if kind == "q" and ev.get("no_answer"):
				author_ids.add(n)
				info_ids.add(n)
				state[n] = "chat"
			if ev.get("raw"):	# imported entry kept verbatim (ledger_import)
				blocks[n] = entries._raw_with_edits(kind, ev)
				if kind == "q" and ev.get("topic") and not entries.q_field(blocks[n], "Topic"):
					blocks[n] = _with_topic(blocks[n], ev["topic"])
				if ev.get("raw_closed"):
					rawc.add(n)
		elif kind == "q" and e == "reply" and n in waiting and n not in author_ids and item_facts._asks_author(ev):
			author_ids.add(n)	# the master asks again about an answered question: it goes on as a conversation
			if n in closed:
				del closed[n]
				blocks[n] = _raw_open_form(kind, base[n])
			blocks[n] = _new_prompt(blocks[n], ev, d)
			state[n] = "open"
		elif n not in blocks or e == "tokens":	# 10.2.0: tokens events are summed below (open and closed tasks)
			continue
		elif kind == "q" and e == "set":
			for state_blocks in (blocks, base):
				if n not in state_blocks:
					continue
				if ev.get("project"):
					state_blocks[n] = entries._with_project(state_blocks[n], ev["project"])
				if "topic" in ev:
					state_blocks[n] = _with_topic(state_blocks[n], ev["topic"])
				if "title" in ev:
					state_blocks[n] = _with_question_fields(state_blocks[n], {"title": ev["title"]})
		elif n in author_ids and e in ("reply", "reopen"):
			if ev.get("project"):
				blocks[n] = entries._with_project(blocks[n], ev["project"])
			if item_facts._asks_author(ev):
				blocks[n] = _new_prompt(blocks[n], ev, d)
				state[n] = "open"
		elif kind == "q" and n not in author_ids and e == "followup":	# a master question becomes a chat
			author_ids.add(n)
			if n in closed:
				del closed[n]
				blocks[n] = _raw_open_form(kind, base[n])
			state[n] = "chat"
		elif n in author_ids and e in ("followup", "answer", "close", "superseded"):
			state[n] = "chat"
		elif state[n] == "open":
			b = blocks[n]
			if kind == "q" and e == "asked":
				blocks[n] = re.sub(r"(?m)^- Asked: (\S+) \(last: \S+\)$", lambda m: f"- Asked: {m.group(1)} (last: {d})", b)
			elif kind == "q" and e == "edit":
				blocks[n] = _with_question_fields(b, ev)
			elif kind == "q" and e == "picture":
				blocks[n] = _with_pictures(b, ev.get("pictures") or [])
			elif kind == "t" and e == "status":
				waits.pop(n, None)
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {ev.get('text', '')} ({d})", b)
			elif kind == "t" and e == "block":
				if announced is not None:
					announced.discard(n)
				waits[n] = ([str(x) for x in ev.get("on") or []], str(ev.get("reason") or ""), d)
				if not is_held(b):	# a paused task stays paused; the wait shows when it is resumed
					blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: open ({d})", b)
			elif kind == "t" and e == "dep_done" and n in waits:
				actions_done.setdefault(n, set()).add(ev.get("key"))
			elif kind == "t" and e == "wait_release" and announced is not None:
				announced.add(n)
			elif kind == "t" and e in ("pause", "resume", "prerelease", "postrelease"):
				if e == "prerelease" or (e == "resume" and not is_held(b)):	# finished, or resumed by hand: the wait ends
					waits.pop(n, None)
				# A paused task stays open: its Status line reads PAUSED (+ reason); a pre-release task reads
				# "DONE, PRE-RELEASE" (+ note); resume restores "open".
				if e == "pause":
					note = "PAUSED" + (": " + str(ev["reason"]) if ev.get("reason") else "")
				elif e == "prerelease":
					note = PRERELEASE_STATUS + (": " + str(ev["reason"]) if ev.get("reason") else "")
				elif e == "postrelease":
					note = POSTRELEASE_STATUS + (": " + str(ev["reason"]) if ev.get("reason") else "")
				else:
					note = "open"
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {note} ({d})", b)
			elif kind == "t" and e == "amend":
				blocks[n] = entries._with_amendment(b, d, ev.get("text", ""))
			elif kind == "t" and e == "set":
				if "on" in ev:
					if announced is not None:
						announced.discard(n)
					waits.pop(n, None)
					if ev["on"]:
						waits[n] = (list(ev["on"]), "", d)
				if "title" in ev:
					b = f"### T{n} | {ev['title']}\n" + b.partition("\n")[2]
				if "text" in ev:
					b = re.sub(r"(?m)^- Task: .*(?:\n[ \t].*)*", lambda m: "- Task: " + entries._task_text(ev["text"]), b, count=1)
				blocks[n] = b
			elif n in rawc and e in ("answer", "superseded", "done"):	# verbatim closed entry: close it unchanged
				rawc.discard(n)
				base[n] = _raw_open_form(kind, b)
				state[n] = "closed"
				closed[n] = ev
			elif kind == "q" and e in ("answer", "superseded"):
				text = ev.get("text", "") if e == "answer" else f"superseded by Q{ev.get('by')}"
				base[n] = b
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: answered {d}", b).rstrip("\n") + f"\n- Answer: {entries._message_lines(text)}\n"
				state[n] = "closed"
				closed[n] = ev
			elif kind == "t" and e == "done":
				waits.pop(n, None)
				base[n] = b
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: done {d}", b).rstrip("\n") + f"\n- Result: {ev.get('text', '')}\n"
				state[n] = "closed"
				closed[n] = ev
		elif e == "reopen" and n in base:
			# A task returns to the queue, not to a prior "doing" or "review" status.
			blocks[n] = _raw_open_form(kind, base[n]) if kind == "t" else _new_prompt(base[n], ev, d)
			state[n] = "open"
			del closed[n]
	if numbers_only:	# whether a question is open is decided by the events above; nothing below changes it
		return {"Q%d" % n for n in blocks if state[n] == "open"}
	stored_only = checks_only and dependencies is None	# nobody asks whether a wait is over
	owners = store.project_ids(events) if host.up("PROJECTS") and not stored_only else {}
	if waits and not stored_only:	# BLOCKED is derived from unmet dependencies
		busy, open_questions, held = _open_numbers(events, blocks, state, waits, question_view)
		for n, (on, note, d) in waits.items():
			left = [x for x in on if busy(x, actions_done.get(n, ()))]
			questions = [int(ref[1:]) for ref in left if ref in open_questions]
			if dependencies is not None:
				dependencies[n] = {"on": on, "remaining": left, "questions": questions,
				                   "answered": [int(ref[1:]) for ref in on if ref not in left and re.fullmatch(r"Q[0-9]+", ref)],
				                   "paused": is_paused(blocks[n]) or is_postrelease(blocks[n])}
				if host.up("PROJECTS"):
					dependencies[n]["project_id"] = owners.get(("t", str(n)), "home")
			refused = [ref for ref in left if ref in held]
			if refused:
				note = " ".join(filter(None, [note, "(%s closed without an answer; after a yes: t-set %s --after none)" % (", ".join(refused), n)]))
			if left and not is_held(blocks[n]):
				blocks[n] = re.sub(r"(?m)^- Status: .*$", lambda m: f"- Status: {WAIT_STATUS}{', '.join(left)}{': ' + note if note else ''} ({d})", blocks[n])
				if active_waits is not None:
					active_waits[n] = {"remaining": left, "questions": questions}
	if checks_only:
		return [blocks[n] for n in sorted(blocks) if state[n] == "open"], []
	# 10.2.0: "- Tokens:" / "- Created:" / "- Ledger:" lines after the Status line, only for items with such data (others byte-identical)
	if kind == "t":
		spans, summ, facts = timing.task_spans(events), token_sums.task_token_summary(events), item_facts.task_facts(events)
		for n in blocks:
			lines = (["- Tokens: " + timing.tokens_note(summ[n], timing.span_text(spans.get(n), view=True))] if n in summ else [])
			if n in waits and waits[n][0]:
				lines.append("- After: " + ", ".join(waits[n][0]))
			project = facts.get(n, {}).get("project")
			if project:
				blocks[n] = entries._with_project(blocks[n], project)
			if facts.get(n, {}).get("only_provider"):
				lines.append("- Only provider: " + facts[n]["only_provider"])
			ft = item_facts.task_facts_text(facts[n]) if n in facts else ""
			blocks[n] = item_facts._insert_after_status(blocks[n], lines + (["- Ledger: " + ft] if ft else []))
			if facts.get(n, {}).get("topic"):
				blocks[n] = _with_topic(blocks[n], facts[n]["topic"])
	else:
		for ev in events:	# pictures named by a reply, reopen, edit or follow-up belong to the question like q-picture ones
			if ev.get("kind") == "q" and ev.get("event") in ("reply", "reopen", "edit", "followup", "picture") and ev.get("pictures"):
				n = int(ev["id"]) if str(ev.get("id")).isdigit() else None
				if n in blocks:
					blocks[n] = _with_pictures(blocks[n], ev["pictures"], ev.get("replace_pictures"))
		facts = item_facts.q_facts(events)
		if threads is None:
			threads = question_threads(events) if author is not None or any(
				ev.get("kind") == "q" and (ev["event"] in ("reopen", "merge", "split") or ev.get("split_from") or item_facts._asks_author(ev))
				for ev in events) else {}
		for n in blocks:
			if n in author_ids:
				if state[n] == "chat":
					if author is None:
						continue
					thread = threads[n]
					status = {"master": "Waiting for master", "answered": "Answered", "closed": "Closed"}[thread["turn"]]
					first = next(m for m in thread["messages"] if not m.get("copied"))
					blocks[n] = _with_question_fields(blocks[n], {"text": first["text"], "default": None})
					if thread.get("info") and thread["turn"] == "answered":
						status = "For information"
					blocks[n] = blocks[n].replace("\n- Status: open\n", f"\n- Status: {status}\n")
				blocks[n] += _transcript(threads[n])
			elif n in threads and (len(threads[n]["messages"]) > 2 or threads[n].get("split_from")):
				blocks[n] += _transcript(threads[n])
			if n in facts and facts[n]["prov"].get("task") and not entries.q_field(blocks[n], "Tasks"):
				blocks[n] = entries._with_tasks(blocks[n], facts[n]["prov"]["task"])
			if n in facts:
				ct, ft = item_facts.q_created_text(facts[n]), item_facts.q_facts_text(facts[n])
				blocks[n] = item_facts._insert_after_status(blocks[n], (["- Created: " + ct] if ct else []) + (["- Ledger: " + ft] if ft else []))
	if host.up("PROJECTS"):
		for n in blocks:
			blocks[n] = _with_project_id(blocks[n], owners.get((kind, str(n)), "home"))
	if kind == "q" and threads:
		_link_lines(blocks, state, closed, threads)
	if author is not None:
		author.update({n: block for n, block in blocks.items() if state[n] == "chat"})
	if kind == "q":
		for n in item_facts.plain_approvals(events) & blocks.keys():
			blocks[n] = re.sub(r"(?m)^- Approval options: \d+\n", "", blocks[n])
	if closings is not None:
		closings.update(closed)
	return [blocks[n] for n in sorted(blocks) if state[n] == "open"], [blocks[n] for n in closed]


def _with_project_id(block, key):
	"""Expose routing separately from any display label in a generated view."""
	return block.replace("\n", "\n- Project ID: " + key + "\n", 1)


def _finished_jobs(jobs):
	"""Match the latest registration by exact job name, falling back to archived runs for removed jobs."""
	from pathlib import Path
	current = {e["agent"]: e for e in host.up("read_procs")() if isinstance(e, dict) and e.get("kind") == "agent"
	           and isinstance(e.get("agent"), str) and e["agent"] in jobs}
	finished = {job for job, e in current.items() if e.get("done") or e.get("final") or e.get("archived") or e.get("ended")
	            or (isinstance(e.get("status"), str) and host.up("status_final")(e, decorated=True))}
	missing = jobs - current.keys()
	if missing:
		for path in (Path(host.up("STATE")) / "archive").glob("procs-*.jsonl"):
			for _, e, _ in store.read_jsonl(str(path)):
				if isinstance(e, dict) and e.get("kind") == "agent" and isinstance(e.get("agent"), str) and e["agent"] in missing:
					finished.add(e["agent"])
	return finished


def _open_numbers(events, blocks, state, waits, question_view=None):
	"""Return the dependency predicate, the open question references and those closed without an answer (`unanswered`), which
	still block. A task dependency lasts until pre-release or closure.
	A number without events counts as closed when it was archived (watermark), else as open."""
	questions = set()
	if any(ref[:1] == "Q" for refs, _, _ in waits.values() for ref in refs):	# no wait names a question: none is replayed
		made = question_view() if question_view else events.questions if isinstance(events, store._AnswerEvents) else None
		questions = _replay("q", events, numbers_only=True) if made is None else {"Q%d" % q_num(b) for b in made[0]}
	known = {"%s%s" % (str(ev.get("kind")).upper(), ev.get("id")) for ev in events if ev.get("event") in ("add", "ask")}
	marks = {str(ev.get("kind")).upper(): int(format._num(ev.get("max_id"))) for ev in events if ev.get("event") == "watermark"}
	version = _release_version(host.up("kit_version")()) if any(ref.startswith("version ") for refs, _, _ in waits.values() for ref in refs) else None
	jobs = {ref[6:] for refs, _, _ in waits.values() for ref in refs if ref.startswith("agent ")}
	finished = reuse.kept("finished jobs", (jobs, reuse.stamp(f"{host.up('STATE')}/procs.json")), lambda: _finished_jobs(jobs)) if jobs else set()
	now = time.time()
	shut = {ref for refs, _, _ in waits.values() for ref in refs if ref[0] == "Q" and ref in known and ref not in questions}
	threads = question_threads(events) if shut else {}
	questions.update(ref for ref in shut if threads.get(int(ref[1:]), {}).get("local_turn") == "author")
	held = set()
	held |= {ref for ref in shut if item_facts.unanswered(threads, int(ref[1:])) or item_facts.refused(threads, int(ref[1:]))}

	def is_open(ref, completed=()):
		"""True while the referenced item, job, action, date or version is outstanding."""
		if ref.startswith("author "):
			return ref.split(" ", 2)[1] not in completed
		if ref.startswith("agent "):
			return ref[6:] not in finished
		if ref.startswith("date "):
			target = timefmt.parse_local(ref[5:])
			return target is None or now < target
		if ref.startswith("version "):
			target = _release_version(ref[8:])
			return target is None or version is None or version < target
		n = int(ref[1:]) if ref[1:].isdigit() else 0
		if ref not in known:
			return n > marks.get(ref[:1], 0)
		return ref in questions or ref in held if ref[0] == "Q" else state.get(n) == "open" and not is_prerelease(blocks[n])
	return is_open, questions, held


def _raw_open_form(kind, b):
	"""The open form of a verbatim closed entry (for reopen): result line dropped, status open."""
	if kind == "q":
		b = re.sub(r"(?m)^- Answer: .*(?:\n[ \t].*)*\n?", "", b)
		return re.sub(r"(?m)^- Status: .*$", "- Status: open", b)
	b = re.sub(r"(?m)^- Result: .*\n?", "", b)
	m = re.search(r"(?m)^- Added: (\S+)", b)
	return re.sub(r"(?m)^- Status: .*$", lambda mm: "- Status: open (%s)" % (m.group(1) if m else timefmt.format_local(fmt="%Y-%m-%d")), b)


def q_num(e):
	"""Return the question number of the markdown entry E."""
	return int(re.match(r"### Q(\d+) ", e).group(1))


def q_attached_pictures(e):
	"""Return the explicit picture references in a question block."""
	try:
		paths = json.loads(entries.q_field(e, "Pictures"))
	except ValueError:
		return []
	return [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []


def _with_pictures(block, paths, replace=False):
	"""Add picture paths to a replayed or legacy question block; REPLACE drops the attached ones first."""
	line = "- Pictures: " + json.dumps(list(dict.fromkeys(([] if replace else q_attached_pictures(block)) + paths)))
	if re.search(r"(?m)^- Pictures: ", block):
		return re.sub(r"(?m)^- Pictures: .*$", lambda m: line, block, count=1)
	return re.sub(r"\n", lambda m: "\n" + line + "\n", block, count=1)


def _release_version(text):
	"""Parse a numeric MAJOR.MINOR.PATCH release into a comparable tuple."""
	return tuple(map(int, text.split("."))) if re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}", text) else None
