"""Checks of the text the master writes into a question or task, before anything is written: no own option of the command in the
text, and no talk of a button on a question which has no working one. Author text passed on by the dashboard is not checked."""
import os
import re
import sys

from smk.ledger import access
from smk.base import trigger_words
from smk.base.errors import KitError
from smk.base.flat import submod as _submod
from smk.cli import options

SKIP = "--no-button-check"
_OPTION = re.compile(r"(?<![\w-])--[a-z][a-z-]*(?![\w-])")
_TICKS = re.compile(r"(`+)(.+?)\1", re.S)
_BUTTON = re.compile(r"(?i)(?<![\w-])buttons?(?![\w-])")
# every command which writes into a question has these
CLEAR = "--clear-buttons"
NO_ANSWER = "--no-answer-needed"
ALLOW_TRIGGER = "--allow-trigger"
QUESTION = (CLEAR, NO_ANSWER, "--action", "--end-action", "--picture", "--ask", "--default", "--note", "--replace", "--task", "--newlines", "--project", SKIP)


def _from_dashboard():
	return bool(os.environ.get("SESSION_MASTER_DASHBOARD_WRITE"))


def _bare(text):
	"""TEXT without what stands in backticks."""
	return _TICKS.sub(" ", text)


def refuse_options(text, own, order):
	"""Refuse TEXT which holds one of the options OWN of the command as a word; ORDER shows the right command line."""
	found = next((word for word in _OPTION.findall(_bare(text)) if word in own), None)
	if found and not _from_dashboard():
		raise KitError(f"'{found}' stands in the text: put options before '--', the text goes last ({order}). "
		               "A text which means the word itself puts it in backticks. Nothing was changed.", code=2)


def trigger_check(allowed, *texts):
	"""Refuse the first write of TEXTS which hold a configured trigger word; `--allow-trigger` (ALLOWED) writes them unchanged."""
	if allowed or _from_dashboard():
		return
	access.current(_submod)
	from smk.ledger import host
	words = trigger_words.found(host.up("CONFIG"), *texts)
	if words:
		raise KitError(f"WARNING: wording which can trigger safeguards: {', '.join(words)}. Reword it, or repeat the command with "
		               f"{ALLOW_TRIGGER} before the message (and before any --action) to write it unchanged. Nothing was changed.", code=2)


def skip_reason(args):
	"""Take `--no-button-check REASON` out of ARGS; None without it."""
	if SKIP not in args:
		return None
	reason = options._opt(args, SKIP)
	return usable_reason(None if SKIP in args else reason)


def usable_reason(reason):
	"""The REASON given with `--no-button-check` on one line; refused when it says nothing."""
	if not reason or not reason.strip() or reason.startswith("--"):
		sys.exit(f'{SKIP} needs a reason, once: {SKIP} "WHY". Nothing was changed.')
	return " ".join(reason.split())


def _working(n):
	"""True when question N has script buttons and every one of them can be started."""
	ledger = access.current(_submod)
	from smk.ledger import script_actions
	from smk.session import script_runs
	events = ledger.ledger_events(False)
	actions = script_actions.of(events, n)
	if not actions:
		return False
	key = script_actions.state(events, n)[0]
	try:
		for action in actions:
			script_runs.check(action, key)
			script_runs.refuse_not_executable(action["path"])
	except (KitError, OSError):
		return False
	return True


def button_check(text, n=None, adding=False, reason=None):
	"""Refuse TEXT which speaks of a button when question N (None: a new one) has no working button after this write; ADDING: the
	command attaches buttons. REASON lets it through; returns it then, for `written`."""
	if adding or _from_dashboard() or not _BUTTON.search(_bare(text)):
		return None
	if n is not None and _working(n):
		return None
	if reason:
		return reason
	raise KitError("text names buttons, the question has none that works. Attach them (--action 'LABEL' SCRIPT before '--'), put the "
	               f'word in backticks, or give {SKIP} "WHY". Nothing was changed.', code=2)


def clear_flag(args, n, attaching=False):
	"""Take `--clear-buttons` out of ARGS; True when the write removes the buttons of question N. Refused while one of them runs."""
	if CLEAR not in args:
		return False
	while CLEAR in args:
		args.remove(CLEAR)
	if attaching:
		sys.exit(f"{CLEAR} and --action exclude each other. Nothing was changed.")
	access.current(_submod)
	from smk.ledger import script_actions
	script_actions.refuse_others()
	from smk.session import script_runs
	script_runs.refuse_running(n)
	return True


def stays_open(n, how, ask=False, attaching=False, clear=False):
	"""Refuse a write which leaves a question with script buttons answered or closed: its buttons would stop working. HOW: "reply"
	(q-reply), "write" (q-write: a reply only when the author wrote last, else it asks again or edits) or "note" (no state change)."""
	if clear or _from_dashboard():
		return
	ledger = access.current(_submod)
	from smk.ledger import script_actions
	events = ledger.ledger_events(False)
	thread = ledger.question_threads(events).get(n)
	if not thread or thread.get("continuous") or not (attaching or script_actions.of(events, n)):
		return
	if how == "note":
		inactive = thread["turn"] not in ("author", "master")
	else:
		inactive = not ask and (how == "reply" or thread["turn"] == "master" and bool(thread["chat"]))
	if inactive:
		raise KitError(f"Q{n} has script buttons and this write leaves it answered or closed, which disables them. Give --ask to keep it "
		               f"open (q-reply, q-write) or {CLEAR} to remove them. Nothing was changed.", code=2)


def written(n, adding=False, skipped=None):
	"""After a write into question N: record a skipped button check and say which buttons it has (ADDING: a change of them said it itself)."""
	ledger = access.current(_submod)
	from smk.ledger import script_actions
	if skipped:
		script_actions.check_skipped(n, skipped)
	if not adding:
		actions = script_actions.of(ledger.ledger_events(False), n)
		print(f"Q{n}: " + ("buttons: " + ", ".join(a["label"] for a in actions) if actions else "no buttons"))


def answer_check(text, n=None, *, asks=False, no_answer=False, ask=False, default=None, how="", actions=False, clear=False,
                 approval=False, blocks=False, proposed_answers=None):
	"""Refuse, before anything is written, a text for the user to answer which has exactly one real one-click answer, and
	--no-answer-needed where an answer is needed. ASKS: the text is for the user to answer (a new question, --ask, --default);
	HOW "write", "edit" or "reopen" reads that from the state of question N too. What a real answer is: options.answer_choices()."""
	from smk.cli import options as choices
	from smk.ledger import question_wire
	ledger, thread, kept = access.current(_submod), None, None
	if n is not None and ledger.ledger_mode():
		thread = ledger.question_threads(ledger.ledger_events(False)).get(n)
	if no_answer:
		why = ""
		if not ledger.ledger_mode():
			why = "it needs the ledger (master.py ledger-import)"
		elif ask or default is not None:
			why = "it excludes --ask and --default"
		elif approval or thread and thread.get("approval"):
			why = "an approval waits for a decision"
		elif blocks:
			why = "no answer will come, so no task can wait for it (--blocks)"
		elif proposed_answers or choices.labelled_options(text):
			why = "the text has labelled options"
		elif choices.asks_question(text):
			why = "the text asks the user something (a line ends with a question mark), so an answer is needed"
		elif actions:
			why = "action buttons wait for a decision"
		elif n is not None and not clear:
			from smk.ledger import script_actions
			if script_actions.of(ledger.ledger_events(False), n):
				why = f"Q{n} has action buttons which wait for a decision ({CLEAR} removes them)"
		if why:
			raise KitError(f"{NO_ANSWER} is for a confirmation or a status update: {why}. Nothing was changed.", code=2)
		return
	if thread and how:
		turn = thread["turn"]
		asks = asks or how == "reopen" or how == "write" and turn != "master" or how == "edit" and turn == "author"
		new_text = text
		if how == "edit" and text is None and default is not None:
			text = next((m["text"] for m in reversed(thread["messages"]) if m["side"] == "master"), "")
		if turn == "author" and how in ("edit", "write"):
			last = next((m for m in reversed(thread["messages"]) if m["side"] == "master" and not m.get("notice")), {})
			if "proposed_answers" in last:
				proposed_answers, selected = question_wire.edit_choices(last, thread.get("default"), new_text, default)
				if default is None:
					kept = selected
			elif default is None and not choices.answer_choices(text):	# an edit keeps the default
				kept = next((options.q_default(e) for e in ledger.q_load()[1] if ledger.q_num(e) == n), None)
	default = kept if default is None else default
	if not asks or text is None:
		return
	if proposed_answers is not None:
		offer = dict(side="master", proposed_answers=proposed_answers, default=default)
		question_wire.prepare("Q8/1", offer)
		count = sum(not choices._FREE_TEXT.search(a["text"].strip()) for a in offer["proposed_answers"])
	else:
		count = choices.answer_choices(text, default)
	if count == 1:
		raise KitError("A question needs two or more real one-click answers, or none: this one has exactly one. An option which only "
		               "invites free text does not count (the text field is always there). Offer two real choices, or for a "
		               "confirmation or a status update use " + (f"q-write N --replace {NO_ANSWER}" if how == "edit" else NO_ANSWER) +
		               " without --ask and --default. " + (f"The question keeps its default {kept!r}. Give the choices again or remove the default with --default ''. " if kept else "") +
		               "Nothing was changed.", code=2)
