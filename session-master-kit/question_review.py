"""Open-question review for the master (session-master kit submodule, lazy-loaded by recurring_nudges.py).

Builds the text of the `question-review` nudge from recorded ledger facts only: which open questions were asked or changed more than
N hours ago, and which of them a rule can speak about (linked tasks all finished, a newer open question on the same topic, asked
long ago, answered but not handled). Nothing here closes a question; the master decides.
Python standard library only."""
import time

M = globals().get("M")	# injected by master._submod()

MAX_LISTED = 8
DEFAULT_MIN_AGE_HOURS = 24.0
DEFAULT_STALE_DAYS = 7.0
TITLE_CHARS = 48

INSTRUCTION = (
	"Check each named question against the present state. If it was already answered elsewhere (chat, another question, a finished "
	"task) or is no longer relevant, close it with the reason: master.py q-done N \"reason\" (stays visible as \"Closed by the master: "
	"...\"; the person can reopen it). If it is still relevant, leave it open or update its text (master.py q-edit N). When in doubt "
	"leave it open. Never close a question that asks for an approval that is still needed, and never treat silence as a yes.")


def _age(seconds):
	"""Return a short age text such as "5 h" or "9 d" for SECONDS."""
	return "%d d" % (seconds // 86400) if seconds >= 2 * 86400 else "%d h" % max(1, int(seconds // 3600))


def _changed(events):
	"""{question number: (first epoch, last epoch)} of the events that make a question new or changed (not bookmarks or read receipts)."""
	led = M._submod("ledger")
	out = {}
	for ev in events:
		if ev.get("kind") != "q" or ev.get("event") in ("bookmark", "read", "cost", "rule", "handled"):
			continue
		try:
			n = int(ev["id"])
		except (KeyError, TypeError, ValueError):
			continue
		t = led._epoch(ev.get("ts") or ev.get("asked_at") or ev.get("date") or ev.get("asked"))
		if t is None:
			continue
		lo, hi = out.get(n, (t, t))
		out[n] = (min(lo, t), max(hi, t))
	return out


def candidates(now, min_age_hours=DEFAULT_MIN_AGE_HOURS, stale_days=DEFAULT_STALE_DAYS, events=None):
	"""Return (rows, total): the open questions (and answered ones not yet handled) older than MIN_AGE_HOURS since their last change, oldest change first.
	A row is {n, title, asked, changed (ages in seconds), hints [texts]}; TOTAL counts all such questions."""
	led = M._submod("ledger")
	events = led.ledger_events(False) if events is None else events
	threads = led.question_threads(events)
	open_blocks = led.ledger_replay("q", events)[0]
	open_numbers = sorted(led.q_num(b) for b in open_blocks)
	times = _changed(events)
	facts = led.task_facts(events)
	open_tasks = {led.t_num(b) for b in led.ledger_replay("t", events)[0]}
	unhandled = {ev["id"] for ev in led.unhandled_answers(events)}
	rows = []
	for n in sorted(set(open_numbers) | unhandled):
		th = threads.get(n)
		if not th or th.get("starter") != "master" or n not in times or (n not in open_numbers and n not in unhandled):
			continue
		first, last = times[n]
		if now - last < min_age_hours * 3600:
			continue
		hints = []
		linked = sorted(t for t, f in facts.items() if n in f.get("q", ()))
		if linked and not any(t in open_tasks for t in linked):
			hints.append("all linked tasks are finished (%s)" % ", ".join("T%d" % t for t in linked))
		topic = th.get("topic")
		newer = [m for m in open_numbers if m > n and topic and (threads.get(m) or {}).get("topic") == topic
		         and (threads.get(m) or {}).get("project") == th.get("project")]
		if newer:
			hints.append("a newer open question on the topic \"%s\": %s" % (topic, ", ".join("Q%d" % m for m in newer[:3])))
		if now - first > stale_days * 86400:
			hints.append("asked more than %g days ago" % stale_days)
		if n in unhandled:
			hints.append("answered but not handled (master.py q-handled %d once done)" % n)
		rows.append({"n": n, "title": " ".join(str(th.get("title") or "").split()), "asked": now - first, "changed": now - last, "hints": hints,
		             "answered": n in unhandled and n not in open_numbers})
	rows.sort(key=lambda r: (-r["changed"], r["n"]))
	return rows, len(rows)


def compose(rows, total, min_age_hours=DEFAULT_MIN_AGE_HOURS):
	"""Return the nudge text for ROWS (at most MAX_LISTED are named; TOTAL counts all)."""
	answered = sum(1 for r in rows if r.get("answered"))
	lines = ["Question review: %d open question%s not touched for over %g h." % (total - answered, "" if total - answered == 1 else "s", min_age_hours)]
	if answered:
		lines[0] = lines[0].replace("Question review: 0 open questions", "Question review: no open questions")
		lines[0] = lines[0][:-1] + " (plus %d answered, not handled)." % answered
	for r in rows[:MAX_LISTED]:
		title = r["title"] if len(r["title"]) <= TITLE_CHARS else r["title"][:TITLE_CHARS - 1].rstrip() + "..."
		lines.append("Q%d %s (asked %s ago, changed %s ago)%s" % (r["n"], title, _age(r["asked"]), _age(r["changed"]),
		             ": hints: " + "; ".join(r["hints"]) if r["hints"] else ""))
	if total > MAX_LISTED:
		lines.append("and %d more (master.py q-list)" % (total - MAX_LISTED))
	lines.append(INSTRUCTION)
	if answered:
		lines.append("Answered questions are not open, so q-done does not apply: act on the recorded answer first, then master.py q-handled N. "
		             "Never mark an answer handled that has not been acted on.")
	return "\n".join(lines)
