"""q-history, t-show / q-show and the conversation list."""
import os
import re
import sys
from smk.base.errors import KitError
from smk.base import task_waits, timefmt
from smk.base import platform_compat as PC
from smk.ledger import items
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store, records, revisions
from smk.ledger import entries
from smk.ledger import timing
from smk.ledger import token_sums
from smk.ledger import item_facts
from smk.ledger import replay
from smk.ledger import seen
from smk.ledger import views
from smk.ledger import archive
from smk.ledger import append
from smk.ledger import chat
open = PC.text_open  # text files are UTF-8 on every OS


def item_history(kind, n):
	"""Read past versions on demand, including earlier edits and archived items."""
	path = places.ledger_path()
	state = revisions.load(path)
	ref = kind.upper() + str(n)
	evs = [e for e in records.facts(state) if e.get("kind") == kind and str(e.get("id")) == str(n)]
	if not evs:
		print(f"no events for {kind.upper()}{n}")
		return
	runs = set()
	for row in revisions.history(path):
		if row["n"] > state.n:
			break
		if kind == "t":
			for key, value in row["put"].items():
				if key.startswith("R:") and "/" not in key:
					if int(n) in value.get("tasks", []):
						runs.add(key)
					else:
						runs.discard(key)
		parts = []
		for key, value in row["put"].items():
			if key.split("/")[0] not in runs | {ref} and key != "archive/" + ref:
				continue
			if isinstance(value, dict):
				parts.extend(f"{k}={str(v)[:120]}" for k, v in value.items() if k not in ("ts", "session", "order"))
			else:
				parts.append(f"{key}={value}")
		if parts:
			print(f"{row['ts']} [{row['by']}] {ref} {row['op']} {' '.join(parts)}")
	if kind == "t":	# 10.2.0: token/time total of the task (when it has tokens events) and its open time
		s = token_sums.task_token_summary(evs).get(int(n))
		sp = timing.span_text(timing.task_spans(evs).get(int(n)))
		if s:
			print(f"T{n} tokens: {timing.tokens_note(s, sp)}")
		elif sp:
			print(f"T{n} {sp}")
	if kind == "q":	# 10.2.0: provenance of the question (only when recorded)
		pv = item_facts.q_provenance(evs)
		if pv:
			print(f"Q{n} created: {pv}")


SHOW_MESSAGES = 3	# q-show prints the last messages of a conversation; --full prints all


def _trim_conversation(block, n, keep=SHOW_MESSAGES):
	"""BLOCK with only the last KEEP messages of its "- Conversation:" section and a line naming the left-out ones."""
	head, sep, rest = block.partition("\n- Conversation:\n")
	if not sep:
		return block
	lines = rest.split("\n")
	end = next((i for i, line in enumerate(lines) if line and not line.startswith("  ")), len(lines))
	starts = [i for i, line in enumerate(lines[:end]) if line.startswith("  ") and not line.startswith("   ")]
	if len(starts) <= keep:
		return block
	skipped = len(starts) - keep
	note = "  (%d earlier message%s: q-show %d --full)" % (skipped, "" if skipped == 1 else "s", n)
	return head + sep + "\n".join([note] + lines[starts[skipped]:])


def item_show(kind, n, full=False):
	"""t-show / q-show: one task or question (open or done) plus its last 3 ledger events; a question shows the last 3 messages
	of its conversation unless FULL."""
	active_waits = {}
	dependencies = {}
	before = replay.question_threads(store.ledger_events(False)).get(int(n), {}).get("revision") if kind == "q" else None
	head, opn, done = (views.t_load(active_waits, dependencies) if kind == "t" else views.q_load())
	num = entries.t_num if kind == "t" else replay.q_num
	found = [e for e in list(opn) + list(done) if num(e) == int(n)]
	if kind == "q" and not found:
		block = conversations()[1].get(int(n)) or archive.archived_questions({int(n)}).get(int(n))
		if block:
			found.append(block)
	if not found:
		raise KitError(f"{kind.upper()}{n} not found (see {kind}-list --all)")
	block = _display_task_block(found[0], active_waits.get(int(n))) if kind == "t" else found[0]
	if kind == "q" and not full:
		block = _trim_conversation(block, int(n))
	printed = []	# size of each printed part: the host cuts the whole output, not the question block alone

	def say(line):
		printed.append(len(line) + 1)
		print(line)
	say(block.rstrip("\n"))
	wait = dependencies.get(int(n))
	if wait:
		say("- waits: " + ", ".join(f"{ref} ({'open' if ref in wait['remaining'] else 'closed'})" for ref in wait["on"]))
	if kind == "q":
		names = _picture_names(found[0])
		if names:
			say("  Pictures: " + names)
		if places.ledger_mode():
			thread = chat.question_snapshot(archive_ids=(int(n),))[3][int(n)]
			say("  Read status: " + {True: "Read", False: "Unread", None: "No master message"}[thread["read"]])
			if thread.get("closure"):
				say("  Closure: " + thread["closure"] + " (closed without an answer)")
		if places.ledger_mode() and entries.q_field(block, "Topic"):
			export = host.submod("question_topics").show(int(n))
			if export:
				say("  " + export)
	if kind == "t":	# 10.10.0: open questions that come from or block this task
		qids = set(item_facts.task_facts(store.ledger_events(False)).get(int(n), {}).get("q", [])) if places.ledger_mode() else set()
		_h, qopen, _a = views.q_load()
		for e in qopen:
			if int(n) in [int(x) for x in re.findall(r"T(\d+)", entries.q_field(e, "Tasks") or "")]:
				qids.add(replay.q_num(e))
		openq = sorted(replay.q_num(e) for e in qopen if replay.q_num(e) in qids)
		if openq:
			say("  Open questions: " + ", ".join("Q%d" % x for x in openq))
	if places.ledger_mode():
		evs = [e for e in store.ledger_events(False) if e.get("kind") == kind and str(e.get("id")) == str(n)]
		for e in evs[-3:]:
			rest = " ".join(f"{k}={str(v)[:80]}" for k, v in e.items() if k not in ("ts", "session", "kind", "id", "event"))
			if kind == "q":
				rest = " ".join(rest.splitlines())
			say(f"  {e.get('ts')} {e.get('event')} {rest}".rstrip())
	if kind == "q":
		if places.ledger_mode() and thread["starter"] == "master" and thread["turn"] == "closed" and thread.get("closure") == "master":
			reason = thread.get("closing_text", "")
			if reason != "closed":	# q-done without a reason
				reason = re.sub(r"(?i)^closed by the master:?", "", reason)
				say("Closed: " + PC.terminal_text(" ".join(reason.split())))
		threads = replay.question_threads(store.ledger_events(False))
		if threads.get(int(n), {}).get("revision") == before:	# else saved meanwhile: what was printed is unknown, count nothing
			seen.shown_block(int(n), None if full else SHOW_MESSAGES, sum(printed), threads)


def conversations(events=None):
	"""Return indexed threads and author Markdown blocks from the same ledger snapshot."""
	events = store.ledger_events(False) if events is None else events
	author = {}
	threads = replay.question_threads(events)
	replay.ledger_replay("q", events, author=author, threads=threads)
	return threads, author


def q_picture_entries(e, dimensions=False):
	"""Resolve explicit attachments and literal references, including prompts before a follow-up."""
	key = append.entry_project(e) if host.up("PROJECTS") else None
	if host.up("PROJECTS") and key not in host.up("PROJECTS").rows:
		return
	root = host.up("PROJECTS").folder(key) if host.up("PROJECTS") else host.up("PROJECT")
	history = e.partition("\n- Conversation:\n")[2]
	options = {path: letter for letter, path in append.approval_options(e).items()}
	pictures = host.submod("question_pictures")
	kept = pictures.recorded(root, append._question_events(items.all_events(["Q%d" % replay.q_num(e)]), replay.q_num(e)))	# archived events included
	for row, path in pictures.entries(root, history or entries._question_text(e), replay.q_attached_pictures(e), dimensions, kept):
		if path in options:
			row["option"] = options[path]
		yield row, path


def _picture_names(e):
	"""Names of pictures referenced by a question for the CLI."""
	rows = [row for row, _ in q_picture_entries(e)]
	return ", ".join(f'{row["option"]} {row["name"]}' if "option" in row else row["name"]
	                 for row in sorted(rows, key=lambda row: row.get("option", "Z")))


def _blocker_note_labels(notes):
	"""Date only the revision that wrote the displayed note. Estimates can carry it forward."""
	wanted = {f"T{tid}/progress": tid for tid, note in notes.items() if task_waits.manual(note)["reason"] != "No reason recorded"}
	if not wanted:
		return {}
	previous, labels = {}, {}
	today = timefmt.format_local(fmt="%Y-%m-%d")
	for revision in revisions.history(places.ledger_path(), holding=b'/progress"'):
		for key in wanted.keys() & revision["put"].keys():
			tid = wanted[key]
			note = revision["put"][key].get("note") or ""
			if note == previous.get(tid):
				continue
			previous[tid] = note
			labels.pop(tid, None)
			if revision["op"] in ("progress-state", "snooze") or " ".join(note.split()) != notes[tid]:
				continue
			stamp = revision["ts"].strip()
			when = timefmt.parse_local(stamp)
			if when is None:
				stamp = revision.get("date")
				when = timefmt.parse_local(stamp, "%Y-%m-%d")
			if when is not None:
				date = timefmt.format_local(when, "%Y-%m-%d")
				label = timefmt.format_local(when, "%H:%M") if date == today and ":" in stamp[11:16] else date
				labels[tid] = f" (note from {label})"
	return labels


def _display_task_block(block, wait, links=False):
	"""Format an active wait for the CLI, with OSC 8 dashboard links on a terminal."""
	if wait:
		refs = wait["remaining"]
		numbers = ", ".join(refs)
		label = numbers
		if links and sys.stdout.isatty():
			try:
				with open(os.path.join(host.up("STATE"), "dashboard-port"), encoding="utf-8") as f:
					port = int(f.read().strip())
			except (OSError, ValueError):
				port = 0
			if 0 < port <= 65535:
				label = ", ".join(f"\033]8;;http://127.0.0.1:{port}/v2/dashboard#{ref}\033\\{ref}\033]8;;\033\\"
				                  if re.fullmatch(r"[QT][0-9]+", ref) else ref for ref in refs)
		return block.replace("\n- Status: " + replay.WAIT_STATUS + numbers, "\n- Status: Blocked by: " + label, 1)
	return block
