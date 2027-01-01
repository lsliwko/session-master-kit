"""Question rows of the snapshot (detail, impact, links to tasks)."""
from collections import Counter
import re

from smk.base import timefmt
from smk.base.choices import BUTTON
from smk.dashboard import shared
from smk.dashboard import snapshot_cache
from smk.ledger import items
from smk.dashboard import question_search


def has_choices(text):
	"""Recognize a set of option labels even when the choices include links."""
	return len(set(re.findall(r"(?<!\S)\(([a-e])\)(?=\s)", text, re.I))) >= 2


def question_display(text, choices, after_link=False):
	"""Format plain text for pre-wrapped question rows and messages, leaving numbered lines intact."""
	# A link occupies the preceding column. Its following text need not start a new line.
	if after_link:
		text = "x" + text
	if choices:
		text = re.sub(r"(?<=[^\s*-])[ \t]+(?=\([a-e]\)\s)", "\n", text, flags=re.I)
	text = re.sub(r"^([ \t]*)[-*] ", r"\1• ", text, flags=re.M)
	return text[1:] if after_link else text


def question_preview(text, lines):
	"""Return the first configured number of formatted lines, preserving their whitespace."""
	return "\n".join(text.split("\n")[:lines])


def question_options(text):
	"""Extract up to six answer choices from a question prompt."""
	return [re.sub(r"[?.!,;\s]+$", "", opt.strip())
	        for opt in BUTTON.findall(text)[:6]]


def offered(thread):
	"""Expose ordered, complete proposals independently of display formatting."""
	if "prompt" not in thread:
		return {}
	if "proposed_answers" not in thread:
		return {"prompt": thread["prompt"]}
	options = thread["proposed_answers"]
	default = next((_label(a) for a in options if a["id"] == thread["default"]), "")
	return dict(prompt=thread["prompt"], proposed_answers=options, default=default)


def _label(item):
	"""The display label is separate from the complete text sent on selection."""
	return item["text"] if item["id"] == "default" else "(%s) %s" % (item["id"], item["text"])


def options_for(question, text):
	"""Only historical prompts use the legacy parser."""
	if "proposed_answers" in question:
		return [_label(item) for item in question["proposed_answers"]]
	return question_options(text)


def merged_choices(q):
	"""The answer choices of the last question which the master asked in the merged question Q; they are shown, not pressed."""
	asked = [m["text"] for m in q["messages"] if m["side"] == "master" and not m.get("notice") and not m.get("copied")]
	if not asked or q["approval"]:
		return []
	return options_for(q, asked[-1])


def _home_label():
	"""The label of an entry without a Project line; None with a list of names, where the stored project ID decides."""
	return None if shared.ledger.project_names() else shared.P.home_project_name(shared.M.PROJECT, shared.M.CONFIG)


def search_questions(query, project="", *, preview=False):
	"""Rank saved conversations by distinct matching words, then phrase and title/topic matches."""
	ledger = shared.ledger
	names = ledger.project_names()
	archive_ids = {ev["id"] for ev in ledger.archived_question_events() if ev["event"] in ("add", "ask")}
	opened, answered, author, threads = ledger.question_snapshot(archive_ids=archive_ids)
	phrase = " ".join(query.casefold().split())
	words = set(re.findall(r"\w+", phrase))
	ranked = []
	candidates = []
	corpus = {}
	semantic = question_search.configured() if words and not re.fullmatch(r"q\d+", phrase) else None
	can_expand = bool(semantic)
	if preview:
		semantic = None
	for block in opened + answered + list(author.values()):
		n = ledger.q_num(block)
		thread = threads[n]
		project_id = thread.get("project_id", "home")
		if not names and project and project != "all" and project_id != project:
			continue
		title = ledger.q_title(block)
		topic = ledger.q_field(block, "Topic")
		label = ledger.q_field(block, "Project") or shared.P.home_project_name(shared.M.PROJECT, shared.M.CONFIG)
		if names:
			label = names.read(ledger.q_field(block, "Project"), thread.get("project_id"))
			if project and project != "all" and label not in (project, ledger.PROJECT_UNDECIDED):
				continue
		fields = [title, topic, f"Q{n}", label, ledger.q_field(block, "Tasks")]
		fields.extend(message["text"] for message in thread["messages"])
		fields.extend(item["text"] for message in thread["messages"] for item in message.get("proposed_answers", []))
		matched, best, phrase_match, heading_matches = set(), (0, False), False, 0
		snippet = ""
		if semantic:
			length, counts = 0, Counter()
		for i, field in enumerate(fields):
			plain = " ".join(field.split())
			folded = plain.casefold()
			tokens = re.findall(r"\w+", folded)
			hits = words.intersection(tokens)
			if semantic:
				length += len(tokens)
				if hits:
					counts.update(token for token in tokens if token in hits)
			exact = phrase in folded
			matched.update(hits)
			phrase_match |= exact
			if i < 2:
				heading_matches += len(hits) + int(exact)
			score = (len(hits), exact)
			if score > best:
				best = score
				start = folded.find(phrase) if exact else min(folded.find(word) for word in hits)
				left = max(0, start - 60)
				snippet = ("…" if left else "") + plain[left:left + 240] + ("…" if len(plain) > left + 240 else "")
		if matched or phrase_match or semantic:
			row = {"id": n, "title": title, "topic": topic, "project": label, "turn": thread["turn"], "snippet": snippet,
				       **_info(thread)}
			if "merged_into" in thread:
				row["merged_into"] = thread["merged_into"]
			if shared.M.PROJECTS:
				row["project_id"] = project_id
		if semantic:
			corpus[n] = length, counts
			candidates.append((row, fields[5:]))
		if matched or phrase_match:
			ranked.append(((len(matched), phrase_match, heading_matches, n), row))
	ranked.sort(key=lambda entry: entry[0], reverse=True)
	keywords = [row for _, row in ranked]
	if semantic and candidates:
		return question_search.combine(semantic, query, keywords, candidates, corpus)
	return {"items": keywords, "semantic": can_expand}


def _parse_md_fields(block):
	"""Parse '- Key: Value' bullet lines (including indented continuations) from a ledger markdown block."""
	fields = {}
	order = []
	cur_key = None
	for line in (block or "").splitlines()[1:]:
		if line.startswith("- ") and ":" in line[2:]:
			k, v = line[2:].split(":", 1)
			k = k.strip()
			v = v[1:] if k in ("Question", "Answer") and v.startswith(" ") else v.strip()
			cur_key = k
			if k in fields:
				fields[k] = fields[k] + "\n" + v
			else:
				fields[k] = v
				order.append(k)
		elif cur_key is not None and (line.startswith("  ") or line.startswith("\t")):
			# Remove only the Markdown indent from descriptions and messages.
			fields[cur_key] = fields[cur_key] + "\n" + (line[2:] if cur_key in ("Task", "Extra instructions", "Question", "Answer") and line.startswith("  ") else line.strip())
	return fields, order


def _question_task_links():
	"""{question number: [{"id": task, "source": "provenance" | "link"}]}: the tasks explicitly linked to each question now, open or answered.
	"provenance" = the task named when the question was added (--task / --blocks); "link" = a later t-link --q. Dependency waits
	(t-block --on) are not links and stay in blocking_tasks. Built from ledger.task_facts once per ledger/archive revision (one scan, not
	one per question); callers get their own copy, so the cached index is never mutated.
	Returns None when the links cannot be known (no ledger mode, or the index failed): that is not the same as no links."""
	ledger = shared.ledger
	if not ledger.ledger_mode():
		return None

	def build():
		"""One pass over the live and archived events. A raw `blocks` value is a list of task numbers (ledger.parse_tasks), `task` is read with
		ledger.task_ids; both are read the way ledger.task_facts reads them (int() or skipped)."""
		adds = [ev for ev in ledger.archived_question_events() if ev["event"] == "add"]
		return _task_links(adds + list(ledger.ledger_events(False)))

	try:
		paths = [ledger.ledger_path(), *ledger.archived_question_paths()]
		return snapshot_cache._cached_part("question_task_links", snapshot_cache._file_sig(*paths), build)
	except Exception:
		return None


def question_links(n):
	"""_question_task_links for one question N, from the facts which concern it."""
	if not shared.ledger.ledger_mode():
		return None
	try:
		return _task_links(items.link_events(n))
	except Exception:
		return None


def _task_links(events):
	"""The links which EVENTS tell, see _question_task_links."""
	ledger = shared.ledger
	provenance = {}
	for ev in events:
		if ev.get("kind") == "q" and ev.get("event") == "add":
			for t in list(ev.get("blocks") or []) + list(ledger.task_ids(ev.get("task"))):
				try:
					provenance.setdefault(int(ev["id"]), set()).add(int(t))
				except (TypeError, ValueError, KeyError):
					continue
	links = {}
	for t, facts in ledger.task_facts(events).items():
		for q in facts["q"]:
			if str(q).isdigit():
				links.setdefault(int(q), {})[t] = "provenance" if t in provenance.get(int(q), ()) else "link"
	return {q: [{"id": t, "source": s} for t, s in sorted(rows.items())] for q, rows in links.items()}


def _question_detail(block, impact=(), links="unloaded"):
	"""Structured fields of one question, shared by the panel and detail endpoint.
	`tasks` stays the provenance of the question (its Tasks field). `linked_tasks` is every explicit task link now (see _question_task_links),
	a fresh list per row, [] when known to have none and None when the links are unavailable. Pass LINKS (a dict or None) to avoid a lookup
	per question; the default string "unloaded" means look it up."""
	fields, field_order = _parse_md_fields(block)
	if isinstance(links, str):
		links = _question_task_links()
	prompt = fields.get("Question", "")
	display = question_display(prompt, has_choices(prompt))
	return {
		"id": shared.ledger.q_num(block),
		"project": fields.get("Project") or _home_label(),
		"topic": fields.get("Topic", ""),
		"approval": bool(fields.get("Approval options")),
		"attachment_count": len(shared.ledger.q_attached_pictures(block)),
		"title": shared.ledger.q_title(block),
		"question": prompt,
		**({"display_question": display} if display != prompt else {}),
		"asked": fields.get("Asked", ""),
		"board": fields.get("Board", ""),
		"where": fields.get("Where", ""),
		"default": fields.get("Default (OK =)", ""),
		"status": fields.get("Status", "open"),
		# 10.10.0: task numbers the question comes from (the `- Tasks: T1, T2` line)
		"tasks": [int(x) for x in re.findall(r"T(\d+)", fields.get("Tasks", ""))],
		"linked_tasks": None if links is None else [dict(row) for row in links.get(shared.ledger.q_num(block), [])],
		"blocking_tasks": [row["task_id"] for row in impact],
		"answer_impact": list(impact),
		"fields": [{"key": k, "value": fields[k]} for k in field_order if k != "Pictures"],
	}


def _info(thread):
	"""The mark of a question for information which the user has nothing to answer on."""
	return {"info": True} if thread.get("info") and thread["turn"] == "answered" else {}


def _news(thread):
	"""The mark of an unread plain message; a merged question has no news, its target holds what matters."""
	return {"notice": True} if thread["messages"][-1].get("notice") and "merged_into" not in thread else {}


def _asked(asked, thread):
	"""ASKED, the days of a list row, with the time of the last change of THREAD in place of the last day: its status, a message, a note, a
	script result, an edited text or asking again. `status_at` stays the time of the status alone, because the list is sorted by it."""
	times = [thread["status_at"], thread.get("edited_at"), thread.get("asked_at"), *(m["time"] for name in ("messages", "script_lines") for m in thread.get(name, ())[-1:])]
	at = max((t for t in times if t), key=lambda t: timefmt.parse_local(t) or 0, default="")
	if len(at) <= 10:	# older records hold a day only
		return asked
	first, _, last = asked.partition(" (last: ")
	return f"{first} (last: {at})" if last else at


def question_rank(row, read):
	"""The class of a list ROW with the read receipt READ; the page sorts by it, then by `status_at`, newest first.
	1 an unread master reply (green button), 2 to be answered by the user (blue button), 3 unread,
	4 the user wrote or answered and the master has not handled it, 5 read, 6 closed."""
	turn = row["turn"]
	# The row shows "Waiting for master" unless the user is asked again or the master has replied.
	if row["answer_handled"] is False and not (turn in ("answered", "closed") and row["master_replied"]):
		return 4
	if row.get("notice") and read is not True:	# an unread task message
		return 1
	reply = turn == "answered" or (turn == "author" and row["master_replied"] and not row.get("approval"))
	if reply and read is not True and (turn == "answered" or row["author_wrote"]):
		return 1
	if turn == "author":
		return 2
	if turn == "closed":
		return 6
	if turn == "master" and row["answer_handled"] is None:
		return 4
	return 3 if read is False else 5


def _ranked(row):
	"""ROW with its class while unread and once read: the page flips `read` itself and sorts again at once."""
	unread = None if row["read"] is None else False
	row["rank"] = [question_rank(row, unread), question_rank(row, True if row["read"] is not None else None)]
	return row


def _collect_questions_detail(dependencies=None):
	"""Collect question rows with their exchanges and bookmark state, including bookmarked archives."""
	open_questions = []
	questions_detail = []
	other = []
	ledger = shared.ledger
	opn_q, answered, author, threads = ledger.question_snapshot(include_bookmarked_archives=True, include_exports=True)
	can_bookmark = ledger.ledger_mode()
	if dependencies is None:	# the open questions alone: no replay of all tasks
		impacts = ledger.question_task_waits(only=tuple(map(ledger.q_num, opn_q)))
	else:
		impacts = ledger.question_task_waits(dependencies)
	links = _question_task_links()
	for block in sorted(opn_q, key=shared.ledger.q_num):
		first = block.splitlines()[0] if block else ""
		open_questions.append(first.replace("### ", "", 1))
		thread = threads[shared.ledger.q_num(block)]
		questions_detail.append(_ranked(dict(_question_detail(block, impacts.get(shared.ledger.q_num(block), ()), links),
		                             **offered(thread), asked=_asked(shared.ledger.q_field(block, "Asked"), thread), starter=thread["starter"], turn="author", master_replied=thread.get("master_replied", False),
		                             author_wrote=thread["author_wrote"], status_at=thread["status_at"],
		                             **({"merged_into": thread["merged_into"]} if "merged_into" in thread else {}),
		              **({"reply_at": thread["messages"][-1]["time"]} if thread.get("master_replied") else {}),
		                             revision=thread["revision"], link_count=link_count(thread), can_bookmark=can_bookmark,
		                             **_news(thread),
		                             answer_handled=thread["answer_handled"], read=thread["read"],
		                             bookmarked=thread["bookmarked"], exchange_count=thread["exchange_count"],
		                             **({"decision_export": thread["decision_export"]} if "decision_export" in thread else {}),
		                             has_pictures=next(ledger.q_picture_entries(block), None) is not None)))
	by_reply = sorted(author, key=lambda n: threads[n].get("reply_order", -1) if threads[n]["turn"] == "answered" else -1)
	for block in reversed(answered + [author[n] for n in by_reply]):
		n = shared.ledger.q_num(block)
		thread = threads[n]
		other.append(_ranked({"id": n, "project": shared.ledger.q_field(block, "Project") or _home_label(),
		              **({"project_id": thread.get("project_id", "home")} if shared.M.PROJECTS else {}),
		              "tasks": [int(x) for x in re.findall(r"T(\d+)", shared.ledger.q_field(block, "Tasks"))],
		              "linked_tasks": None if links is None else [dict(row) for row in links.get(n, [])],
		              "topic": shared.ledger.q_field(block, "Topic"),
		              **({"decision_export": thread["decision_export"]} if "decision_export" in thread else {}),
		              **({"closure": thread["closure"]} if "closure" in thread else {}),
		              **({"merged_into": thread["merged_into"]} if "merged_into" in thread else {}),
		              "title": shared.ledger.q_title(block), "starter": thread["starter"], "turn": thread["turn"], **_info(thread),
		              "answer_handled": thread["answer_handled"], "read": thread["read"], "master_replied": thread.get("master_replied", False),
		              "author_wrote": thread["author_wrote"],
		              **({"reply_at": thread["messages"][-1]["time"]} if thread.get("master_replied") and thread["turn"] != "closed" else {}),
		              "can_bookmark": can_bookmark and "merged_into" not in thread, "bookmarked": thread["bookmarked"], "exchange_count": thread["exchange_count"],
		              "status_at": thread["status_at"],
		              **_news(thread),
		              "revision": thread["revision"], "asked": _asked(thread["messages"][-1]["time"][:10], thread)}))
	return open_questions, questions_detail, other


def _add_task_question_links(tasks, opened, other, events):
	"""Attach the current state of each distinct linked or dependency question to its task."""
	if not tasks:
		return
	ledger = shared.ledger

	def archived_links():
		"""Index archived question IDs and task provenance once per archive revision."""
		adds = [ev for ev in ledger.archived_question_events() if ev["event"] == "add"]
		return {int(ev["id"]): "answered" for ev in adds}, {
			n: facts["q"] for n, facts in ledger.task_facts(adds).items()
		}

	paths = ledger.archived_question_paths() if ledger.ledger_mode() else []
	states, archive_links = snapshot_cache._cached_part("task_question_archives", snapshot_cache._file_sig(*paths), archived_links) if paths else ({}, {})
	links = {}
	for q in opened + other:
		states[q["id"]] = "open" if q["turn"] == "author" or q["turn"] == "master" and q["starter"] == "author" else "answered"
		for n in q.get("tasks", []):
			links.setdefault(n, set()).add(q["id"])
	facts = ledger.task_facts(events)
	for task in tasks:
		n = task["id"]
		ids = links.get(n, set()).union(archive_links.get(n, ()), task["waiting_questions"], task["answered_questions"])
		ids.update(int(q) for q in facts.get(n, {}).get("q", []) if str(q).isdigit())
		task["linked_questions"] = [{"id": q, "state": states[q]} for q in sorted(ids) if q in states]


def link_count(thread):
	"""How many questions were merged into this one or split from it: such a link does not advance the revision."""
	return len(thread.get("merged", ())) + len(thread.get("split_into", ()))


def add_links(q, thread):
	"""The merge and split links of the question detail Q, and the similar questions of one which is not merged."""
	ledger = shared.ledger
	q["link_count"] = link_count(thread)
	for key in ("merged_into", "split_from", "split_into"):
		if key in thread:
			q[key] = thread[key]
	if thread.get("merged"):
		q["merged"] = thread["merged"]
	if ledger.ledger_mode() and not thread.get("archived") and "merged_into" not in thread:
		q["similar"] = ledger.similar_questions(q["id"])


def mergeable(n, rows):
	"""Return (the rows of the search result ROWS which may be merged into question N, why the others may not: at most 5 sentences)."""
	threads = shared.ledger.question_snapshot()[3]
	links = {source: t["merged_into"] for source, t in threads.items() if "merged_into" in t}
	items, refused, own = [], [], []
	for row in rows:
		why = shared.ledger.merge_refusal(links, threads, n, row["id"])
		if not why:
			items.append(row)
			continue
		if "different projects" in why and row.get("project"):
			why = "Q%d belongs to %s. Only questions of the same project can be merged." % (row["id"], row["project"])
		(own if row["id"] == n else refused).append(why)
	return items, (refused or ([] if items else own))[:5]


def scripts_of(n):
	"""The script buttons of question N with their state, and whether they may be started."""
	if not shared.ledger.ledger_mode():
		return [], False
	from smk.base.errors import KitError
	from smk.dashboard import api_core
	from smk.session import script_runs	# here: the module needs the kit's loader, which a reader of the panels may lack
	try:
		return script_runs.view(items.events(["Q%d" % n]), n)
	except (KitError, OSError) as ex:
		raise api_core.ApiError(503, "unavailable", str(ex)) from ex
