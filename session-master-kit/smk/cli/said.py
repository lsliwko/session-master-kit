"""q-said: record words which the author typed in a session as the answer of a question, found in the records the log search reads."""
import os
import re

from smk.base import timefmt
from smk.base.errors import KitError
from smk.search.log_index import Env
from smk.search.log_readers import File, new_state

_NUMBERED = re.compile(r"(?:Q([0-9]+)(?!\d)(?:[:)]|[ \t]*-(?=\s))?|([0-9]+):)\s*([^\W\d_].*)", re.I | re.S)	# "Q12b", "Q12: b", "Q12 - b", "12: b"
_NOT_TYPED = re.compile(r"<pasted_content\b|^```|^[ \t]*>", re.M)	# quoted and pasted parts are not words of the author
_LETTER = re.compile(r"\(?([a-z])\)?[.!]?", re.I | re.A)


def messages(since):
	"""Texts of author messages recorded at SINCE (epoch seconds) or later."""
	env = Env()
	for path, kind in env.sources():
		try:
			if kind in ("ledger", "report") or os.path.getmtime(path) + 2 < since:
				continue
			state = new_state(env, path, kind)
			if state is None:
				continue
			f = File(env, path, kind, state, full=True)
			read = env.reader(f)
			with open(path, "rb") as h:
				offset = 0
				for line, raw in enumerate(h, 1):
					f.off, f.raw, offset = offset, raw, offset + len(raw)
					try:
						read(raw, line)
					except Exception:  # as in the index: one broken record counts for nothing
						pass
			f.settle()
		except (OSError, ValueError):
			continue
		if not f.void:
			yield from (row[7] for row in f.rows if row[0] == "author" and (timefmt.parse_utc(row[1]) or 0) >= since)


def changed_at(ledger, n):
	"""Epoch from which words count for question N: the second after the last turn, edit, title change, picture, merge or split of it or of a question
	merged with it, by the ledger's history. Reading marks, notices and words recorded before by q-said change nothing."""
	path = ledger.ledger_path()
	history = ledger.host.lazy("revisions").history
	times = [0]
	for q in ledger.host.lazy("merge").component(n):
		ref, previous_title = f"Q{q}", None
		change = re.compile(rf"{ref}/(?:\d+|(?:edit|picture|merge|unmerge|split)/.+)")
		for row in history(path, holding=f'"{ref}'.encode()):
			puts = row["put"]
			title = puts.get(ref, {}).get("title", previous_title)
			if title != previous_title or any(change.fullmatch(key) and not (isinstance(turn, dict) and turn.get("source") == "chat")
			                                  for key, turn in puts.items()):
				times.append(timefmt.parse_utc(row["ts"]))
			previous_title = title
	return int(max(times)) + 1


def _split(text):
	"""(question number, what stands after it, unchanged) of a TEXT which begins with a number, else None."""
	m = _NUMBERED.fullmatch(text.strip())
	return m and (int(m[1] or m[2]), m[3])


def _answers(ledger, snapshot, number, text):
	"""Whether TEXT is exactly an option letter, an option text or yes or no of question NUMBER."""
	opened, answered, _, threads = snapshot
	if number not in threads:
		return False
	options = {o["id"]: o["text"] for o in threads[number].get("proposed_answers") or ()}
	letters = {k.lower() for e in opened + answered if ledger.q_num(e) == number for k in ledger.approval_options(e)} or options
	letter = _LETTER.fullmatch(text)
	return bool(letter and letter[1].lower() in letters or text in options.values() or re.fullmatch(r"(?:yes|no)[.!]?", text, re.I | re.A))


def _only(ledger, snapshot, n, words, text):
	"""Whether the message TEXT is the number N and exactly WORDS without another digit, or lines which each answer a question of their own."""
	if _NOT_TYPED.search(text) or len(text) > 5000:
		return False
	if _split(text) == (n, words):
		return not any(c.isnumeric() for c in words)	# a digit may be the number of another question or task
	lines = [_split(line) for line in text.splitlines() if line.strip()]
	return (None not in lines and (n, words) in lines and len(dict(lines)) == len(lines)
	        and all(_answers(ledger, snapshot, *line) for line in lines))


def record(ledger, n, words):
	"""Record as the answer of question N the WORDS which the author typed in chat, after the question was asked."""
	words = words.strip()
	if not words or len(words) > 4000 or "\0" in words:
		raise KitError("Give 1 to 4000 characters of the author's message.")
	if not ledger.ledger_mode():
		raise KitError("q-said needs the ledger. Run master.py ledger-import first.")
	snapshot = ledger.question_snapshot()
	thread = snapshot[3].get(n)
	if not thread or thread["turn"] == "closed":
		raise KitError(f"Q{n} is not open.")
	number, answer = _split(words) or (n, words)
	if number != n or not any(_only(ledger, snapshot, n, answer, text) for text in messages(changed_at(ledger, n))):
		raise KitError(f"Q{n} not answered: no message of the author since the question last changed is exactly this answer with its number alone "
		               f"(\"Q{n}: ANSWER\", no other digits); ask the author and give it with q-answer, or let the author answer in the panel.")
	letter = _LETTER.fullmatch(answer)
	letter = letter and letter[1].lower()
	if thread.get("approval"):
		if not letter:
			raise KitError(f"Q{n} asks a picture approval: the words must name the letter, else answer it in the dashboard.")
		ledger.q_review(n, "approve", letter.upper(), revision=thread["revision"], said=answer)
		return
	options = {o["id"]: o["text"] for o in thread.get("proposed_answers") or ()}
	if letter and options:
		if letter not in options:
			raise KitError(f"Q{n} has no option ({letter}).")
		ledger.q_answer(n, options[letter], atype="option", chosen=letter, prompt=thread["prompt"], revision=thread["revision"], said=answer)
	else:
		ledger.q_answer(n, answer, atype="option" if letter else None, revision=thread["revision"], said=answer)
