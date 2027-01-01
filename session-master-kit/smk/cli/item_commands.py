"""Handlers of the question and task commands and of the ledger."""
import os
import re
import sys

from smk.base.binding import for_master
from smk.ledger import access
from smk.base import bounds
from smk.base.errors import KitError
from smk.base.flat import submod as _submod
from smk.cli import checks
from smk.cli import options
from smk.cli import table
from smk.cli import text_guard


def _message_text(args, literal=()):
	"""Decode literal backslash-n only when requested, leaving ordinary paths alone."""
	expand = "--newlines" in args
	if expand:
		args.remove("--newlines")
	text = " ".join([*args, *literal])
	return text.replace(r"\n", "\n") if expand else text


def _flag(args, flag):
	"""Take the switch FLAG out of ARGS; True when it was there."""
	found = flag in args
	while flag in args:
		args.remove(flag)
	return found


def _check_lengths(*checks):
	"""Exit with the allowed length when one of CHECKS = (name, text, limit) is too long."""
	try:
		for what, value, limit in checks:
			bounds.check_length(what, value, limit)
	except ValueError as ex:
		sys.exit(str(ex))


_Q_ADD = ("--title", "--board", "--where", "--asked", "--default", "--proposed-answers", "--supersedes", "--topic", "--new-topic", "--approval", "--all-pictures", "--task",
          "--agent", "--session", "--model", "--source", "--category", "--blocks", "--batch", "--project", "--picture", "--newlines", text_guard.NO_ANSWER, text_guard.SKIP)
_Q_WRITE = ("--newlines", "--ask", "--default", "--picture", "--project", "--task", "--note", "--replace", text_guard.NO_ANSWER, text_guard.SKIP, text_guard.CLEAR)


SCRIPT_ARG_MAX = 300


class _Literal(list):
	given = False	# `--` was there, also with nothing after it


def _split_literal(args):
	"""(the words before the first `--`, the words after it, which are always the text)."""
	cut = args.index("--") if "--" in args else len(args)
	literal = _Literal(args[cut + 1:])
	literal.given = "--" in args
	return args[:cut], literal


def _allow_trigger(args):
	"""Take the switch before the remaining text, leaving an identical token inside the text alone."""
	i = int(args[:1] == ["--newlines"])
	if args[i:i + 1] != [text_guard.ALLOW_TRIGGER]:
		return False
	del args[i]
	return True


def _refuse_stray(args, literal):
	if literal.given and args:
		sys.exit(f"{args[0][:60]!r} stands before --: the whole text goes after -- and options need their names. Nothing was changed.")


def _check_message(text, given=()):
	"""Refuse a message which starts with the path of a file: a picture or script which lost its option."""
	words, lines = text.split(None, 1), text.strip().splitlines()
	for word in (words[0].rstrip(":,;") if words else "", lines[0] if lines else "", *given[:1]):	# given: the arguments as typed
		if os.path.isabs(word) and os.path.isfile(word):
			sys.exit('The message begins with the path of a file; use: q-write N --picture PATH [PATH ...] -- "TEXT". Nothing was changed.')


def _actions(args, options_of_command):
	"""Remove the `--action LABEL SCRIPT [ARGS...]` groups from the words before `--`: each runs to the next `--action` or option of
	the command; one closed by `--end-action` keeps such words as script arguments. None without a group, else (groups, the check of
	the session layer)."""
	from smk.session import script_runs
	specs = []
	while "--action" in args:
		start = args.index("--action")
		end = next((i for i in range(start + 1, len(args)) if args[i] in ("--action", "--end-action")), len(args))
		closed = args[end:end + 1] == ["--end-action"]
		if not closed:
			end = next((i for i in range(start + 3, end) if args[i] in options_of_command), end)
		spec = args[start + 1:end]
		if any("\n" in word or "\r" in word for word in spec[1:]) or any(len(word) > SCRIPT_ARG_MAX for word in spec[2:]):	# the cap: ARGS
			sys.exit('--action takes short one-line arguments, the text goes last: --action "LABEL" SCRIPT [ARG ...] -- "TEXT". Nothing was changed.')
		specs.append(spec)
		del args[start:end + closed]
	return (specs, script_runs.validate) if specs else None


def cmd_q_action(name, args):
	"""q-action N (--clear | --action LABEL SCRIPT [ARGS...] ...): attach, replace or remove the script buttons of a question."""
	head, literal = _split_literal(args)
	specs = _actions(head, ("--clear",))
	args = head + (["--"] if literal else []) + literal
	clear = "--clear" in args
	if clear:
		args.remove("--clear")
	if len(args) != 1 or clear == bool(specs):
		sys.exit("usage: master.py q-action N (--clear | --action 'LABEL' SCRIPT [ARGS...] [--action ...])")
	from smk.session import script_runs
	n = checks.item_number(args[0])
	script_runs.refuse_running(n)
	access.current(_submod).q_scripts(n, specs[0] if specs else [], script_runs.validate)
	if specs:
		from smk.ledger import script_actions
		if not script_actions.state(access.current(_submod).ledger_events(False), n)[1]:
			print(f"WARNING: Q{n} is answered or closed: the buttons are not active until it asks again (q-write {n} -- \"TEXT\").")


def cmd_q_add(name, args):
	"""q-add --title T [options] "QUESTION": add an open question to the questions file."""
	usage = ('usage: master.py q-add --title "short title" [--board B] [--where "x,y"] [--asked YYYY-MM-DD] [--default a|TEXT] [--supersedes N]\n'
	         '        [--task N[,N]] [--agent JOB] [--session NAME] [--model ID] [--source chat|demo|review|agent-report] [--category C] [--blocks N[,N]] [--batch ID] [--project NAME] [--topic LABEL [--new-topic]] [--approval [--all-pictures]] [--picture PATH ...] "question"\n'
	         '(--title is required; nothing was added)')
	args, literal = _split_literal(args)
	actions = _actions(args, _Q_ADD)
	raw_choices = options._opt(args, "--proposed-answers", usage=usage)
	reason = text_guard.skip_reason(args)
	pictures = options._picture_args(args, usage)
	kw = {k: options._opt(args, "--" + k, usage=usage) for k in ("board", "where", "title", "asked", "default", "supersedes", "topic")}
	if raw_choices is not None:
		from smk.base import versions
		try:
			kw["proposed_answers"] = versions.loads(raw_choices)
			versions.check(kw, "proposed_answers:a " + " ".join(k + ":s~" for k in kw if k != "proposed_answers"))
			for item in kw["proposed_answers"]:
				versions.check(item, "id:s text:s")
		except ValueError:
			sys.exit("Invalid --proposed-answers JSON")
	if "--approval" in args:
		args.remove("--approval")
		kw["approval"] = True
	if "--all-pictures" in args:
		args.remove("--all-pictures")
		kw["all_pictures"] = True
	no_answer = _flag(args, text_guard.NO_ANSWER)
	new_topic = "--new-topic" in args
	if new_topic:
		args.remove("--new-topic")
	pv = {k: options._opt(args, "--" + k, usage=usage) for k in ("task", "agent", "session", "model", "source", "category", "blocks", "batch")}	# 10.2.0
	project = options._opt(args, "--project", usage=usage)	# 10.9.0: validated by q_add
	allow = _allow_trigger(args)
	question = _message_text(args, literal)
	_refuse_stray(args, literal)
	words = args + literal
	if not question.strip() or not kw.get("title") or (args and args[0].startswith("-") and not args[0].startswith("- ")):
		sys.exit(options.missing_args_text(usage, kw.get("title"), words, "question text"))
	_check_message(question, words)
	text_guard.refuse_options(question, (*_Q_ADD, "--action", "--end-action"), 'q-add --title T [--action "LABEL" SCRIPT] -- "TEXT"')
	text_guard.trigger_check(allow, kw["title"], question, kw.get("default"), *(item["text"] for item in kw.get("proposed_answers", ())))
	text_guard.answer_check(question, proposed_answers=kw.get("proposed_answers"), asks=True, no_answer=no_answer, default=kw.get("default"),
	                        actions=bool(actions), approval=bool(kw.get("approval")), blocks=bool(pv["blocks"]))
	skipped = text_guard.button_check(question, adding=bool(actions), reason=reason)
	if kw.get("supersedes"):
		try:
			kw["supersedes"] = int(str(kw["supersedes"]).lstrip("Qq"))
		except ValueError:
			sys.exit(usage)
	ledger = access.current(_submod)
	ledger.check_choice(pv["source"], ledger.Q_SOURCES, "--source")
	ledger.check_choice(pv["category"], ledger.Q_CATEGORIES, "--category")
	qtasks = ledger.parse_tasks(pv["task"]) if pv["task"] else []	# 10.10.0: one or several tasks the question comes from
	prov = {"task": (qtasks[0] if len(qtasks) == 1 else qtasks) if qtasks else None, "agent": pv["agent"], "session_name": pv["session"],
	        "model": pv["model"], "source": pv["source"], "category": pv["category"],
	        "blocks": ledger.parse_tasks(pv["blocks"]) if pv["blocks"] else None}
	kw["pictures"] = pictures
	_check_lengths(("question title", kw["title"], bounds.QUESTION_TITLE_MAX), ("question text", question, bounds.TEXT_MAX))
	n = ledger.q_add(question, prov=prov, batch=pv["batch"], project=project, scripts=actions, new_topic=new_topic, no_answer=no_answer, **{k: v for k, v in kw.items() if v or k == "proposed_answers"})
	text_guard.written(n, bool(actions), skipped)
	if no_answer:
		ledger.say_no_answer(n)


def cmd_q_picture(name, args):
	"""q-picture N PATH [PATH ...]: attach pictures to an open question."""
	access.current(_submod).q_add_pictures(checks.item_number(args[0]), args[1:])


def cmd_q_edit(name, args):
	"""q-edit N [--title T] [--default D] [--project NAME] [--text Q] [--picture PATH ...] [--add-picture PATH ...]: edit an open question."""
	import argparse
	parser = argparse.ArgumentParser(prog="master.py q-edit", add_help=False, allow_abbrev=False)
	parser.add_argument("number", metavar="N")
	parser.add_argument("--newlines", action="store_true")
	for flag, label in (("title", "T"), ("default", "D"), ("project", "NAME"), ("text", "QUESTION")):
		parser.add_argument("--" + flag, metavar=label)
	parser.add_argument("--picture", metavar="PATH", action="append", default=[], dest="pictures")
	parser.add_argument("--add-picture", metavar="PATH", action="append", default=[], dest="add_pictures")
	parser.add_argument(text_guard.SKIP, metavar="WHY")
	fields = vars(parser.parse_args(args))
	reason = fields.pop("no_button_check")
	if fields.pop("newlines") and fields["text"] is not None:
		fields["text"] = fields["text"].replace(r"\n", "\n")
	number = fields.pop("number")
	if not re.fullmatch(r"[Qq]?[0-9]+", number) or all(value in (None, []) for value in fields.values()):
		parser.error("provide a question number and at least one field to edit")
	n, skipped = checks.item_number(number), None
	if reason is not None:
		reason = text_guard.usable_reason(reason)
	if fields["text"] is not None or fields["default"] is not None:
		text_guard.answer_check(fields["text"], n, asks=fields["default"] is not None, default=fields["default"], how="edit")
	if fields["text"] is not None:
		skipped = text_guard.button_check(fields["text"], n, reason=reason)
	access.current(_submod).q_edit(n, **fields)
	if fields["text"] is not None:
		text_guard.written(n, skipped=skipped)


def cmd_q_chat(name, args):
	"""q-reply N [--project NAME] [--ask [--default D]] [--picture PATH ...] "RESPONSE"."""
	n = checks.item_number(args.pop(0))
	args, literal = _split_literal(args)
	reason = text_guard.skip_reason(args)
	clear = text_guard.clear_flag(args, n)
	tasks = _linked_tasks(args)
	no_answer = _flag(args, text_guard.NO_ANSWER)
	if "--note" in args:
		return _q_note_message(args, literal, n, tasks, {"--ask", "--default", "--picture", "--project"} & set(args) or no_answer, reason, clear)
	pictures = options._picture_args(args, 'usage: master.py q-reply N [--picture PATH ...] "RESPONSE"')
	for flag in ("--project", "--default"):
		if checks._opt_value_missing(args, flag, lambda value: not value.startswith("--")):
			sys.exit("missing value for " + flag)
	project = options._opt(args, "--project")
	default = options._opt(args, "--default")
	ask = "--ask" in args
	if ask:
		args.remove("--ask")
	if default is not None and not ask and not no_answer:
		sys.exit("--default requires q-reply --ask.")
	allow = _allow_trigger(args)
	text = _message_text(args, literal)
	if any(x.startswith("--") for x in args):
		sys.exit(f"Unknown option for {name}. Use -- before literal text.")
	_refuse_stray(args, literal)
	_check_message(text, args + literal)
	text_guard.refuse_options(text, text_guard.QUESTION, 'q-reply N [--ask] -- "TEXT"')
	text_guard.trigger_check(allow, text, default)
	text_guard.answer_check(text, n, asks=ask, no_answer=no_answer, ask=ask, default=default, clear=clear)
	text_guard.stays_open(n, "reply", ask=ask, clear=clear)
	skipped = text_guard.button_check(text, None if clear else n, reason=reason)
	ledger = access.current(_submod)
	ledger.chat_write("reply", n, text, project, ask=ask, default=default, pictures=pictures, no_answer=no_answer, also=_removal(n, clear))
	_cleared(n, clear)
	ledger.after_message(n, text, tasks)
	text_guard.written(n, clear, skipped)
	if no_answer:
		ledger.say_no_answer(n)


def _removal(n, clear):
	"""The event which removes the buttons of question N, for the write of the message; nothing without CLEAR."""
	from smk.ledger import script_actions
	return [script_actions.event(n, [])] if clear else ()


def _cleared(n, clear):
	from smk.ledger import script_actions
	if clear:
		script_actions.attached(n, [])


def _q_note_message(args, literal, n, tasks, refused, reason=None, clear=False):
	"""--note: a plain message into question N which leaves its state as it is."""
	args.remove("--note")
	allow = _allow_trigger(args)
	text = _message_text(args, literal)
	if refused or not text.strip() or any(x.startswith("--") for x in args):
		sys.exit("usage: master.py q-write N --note [--newlines] [--task N[,N]] [--] \"TEXT\"  (no --ask, --default, --picture, --project or --action)")
	_refuse_stray(args, literal)
	_check_message(text, args + literal)
	text_guard.refuse_options(text, text_guard.QUESTION, 'q-write N --note -- "TEXT"')
	text_guard.trigger_check(allow, text)
	text_guard.stays_open(n, "note", clear=clear)
	skipped = text_guard.button_check(text, None if clear else n, reason=reason)
	access.current(_submod).q_message(n, text, tasks, also=_removal(n, clear))
	_cleared(n, clear)
	text_guard.written(n, clear, skipped)


def _linked_tasks(args):
	"""--task N[,N] of q-reply / q-write: the tasks whose completion answers this message."""
	value = options._opt(args, "--task")
	if value is None:
		return []
	if not re.fullmatch(r"[Tt]?[0-9]+(,[Tt]?[0-9]+)*", value):
		sys.exit("--task takes task numbers (N or TN, with commas); nothing written")
	numbers = [checks.item_number(x) for x in value.split(",")]
	if numbers:
		access.current(_submod).check_tasks(numbers)
	return numbers


def cmd_q_write(name, args):
	"""q-write N [--ask] [--default D] [--picture PATH ...] [--project NAME] "TEXT": reply, reopen or edit, as the question's turn allows."""
	usage = 'usage: master.py q-write N [--replace] [--newlines] [--ask] [--default a|TEXT] [--picture PATH ...] [--project NAME] [--] "TEXT"'
	n = checks.item_number(args.pop(0))
	args, literal = _split_literal(args)
	actions = _actions(args, _Q_WRITE)
	if actions:
		from smk.session import script_runs
		script_runs.refuse_running(n)
	reason = text_guard.skip_reason(args)
	clear = text_guard.clear_flag(args, n, bool(actions))
	tasks = _linked_tasks(args)
	no_answer = _flag(args, text_guard.NO_ANSWER)
	if "--note" in args:
		return _q_note_message(args, literal, n, tasks, actions or {"--ask", "--default", "--picture", "--project"} & set(args) or no_answer, reason, clear)
	pictures = options._picture_args(args, usage)
	for flag in ("--project", "--default"):
		if checks._opt_value_missing(args, flag, lambda value: not value.startswith("--")):
			sys.exit("missing value for " + flag)
	project, default = options._opt(args, "--project"), options._opt(args, "--default")
	ask, replace = "--ask" in args, "--replace" in args
	for flag, given in (("--ask", ask), ("--replace", replace)):
		if given:
			args.remove(flag)
	allow = _allow_trigger(args)
	text = _message_text(args, literal)
	if not text.strip() or any(x.startswith("--") for x in args):
		sys.exit(usage)
	_refuse_stray(args, literal)
	_check_message(text, args + literal)
	text_guard.refuse_options(text, text_guard.QUESTION, 'q-write N [--action "LABEL" SCRIPT] -- "TEXT"')
	text_guard.trigger_check(allow, text, default)
	text_guard.answer_check(text, n, asks=ask or default is not None, no_answer=no_answer, ask=ask, default=default, how="write",
	                        actions=bool(actions), clear=clear)
	text_guard.stays_open(n, "write", ask=ask or default is not None, attaching=bool(actions), clear=clear)
	skipped = text_guard.button_check(text, None if clear else n, adding=bool(actions), reason=reason)
	ledger = access.current(_submod)
	ledger.q_write(n, text, ask=ask, default=default, pictures=pictures, project=project, scripts=actions, replace=replace, no_answer=no_answer, clear=clear)
	ledger.after_message(n, text, tasks)
	text_guard.written(n, bool(actions) or clear, skipped)
	if no_answer:
		ledger.say_no_answer(n)


def cmd_q_merge(name, args):
	"""q-merge OPEN MERGED: question MERGED is read and written in OPEN from now on."""
	if len(args) == 2 and args[0] == "--undo":
		access.current(_submod)
		from smk.ledger import merge
		return merge.undo(args[1])
	if len(args) != 2 or not all(re.fullmatch(r"[Qq]?[1-9][0-9]*", a) for a in args):
		sys.exit("usage: master.py q-merge OPEN MERGED")
	access.current(_submod).q_merge(*(checks.item_number(a) for a in args))


def cmd_q_split(name, args):
	"""q-split N [--title T] "TEXT": a new question with the conversation of question N and TEXT as its newest message."""
	usage = 'usage: master.py q-split N [--title T] [--newlines] [--] "TEXT"'
	if not args or not re.fullmatch(r"[Qq]?[1-9][0-9]*", args[0]):
		sys.exit(usage)
	n = checks.item_number(args.pop(0))
	args, literal = _split_literal(args)
	title = options._opt(args, "--title")
	reason = text_guard.skip_reason(args)
	text = _message_text(args, literal)
	if not text.strip() or any(x.startswith("--") for x in args):
		sys.exit(usage)
	_refuse_stray(args, literal)
	_check_message(text, args + literal)
	text_guard.refuse_options(text, (*text_guard.QUESTION, "--title"), 'q-split N [--title T] -- "TEXT"')
	text_guard.answer_check(text, asks=True)
	skipped = text_guard.button_check(text, reason=reason)
	new = access.current(_submod).q_split(n, text, title)
	text_guard.written(new, skipped=skipped)


def cmd_q_similar(name, args):
	"""q-similar N [M "REASON" | M --remove]: the questions offered for a merge with N; none older than 7 days before the oldest of N and its merged ones."""
	usage = 'usage: master.py q-similar N [M "REASON" | M --remove]'
	remove = "--remove" in args
	if remove:
		args.remove("--remove")
	numbers = args[:2]
	if not numbers or not all(re.fullmatch(r"[Qq]?[1-9][0-9]*", a) for a in numbers):
		sys.exit(usage)
	reason = " ".join(args[2:]).strip()
	if (len(numbers) == 2) != bool(reason or remove) or (reason and remove) or len(reason) > 200:
		sys.exit(usage)
	n = checks.item_number(numbers[0])
	ledger = access.current(_submod)
	if len(numbers) == 2:
		return ledger.q_name_similar(n, checks.item_number(numbers[1]), reason)
	ledger.drain_similar()
	rows = ledger.similar_questions(n)
	for row in rows:
		print(f"Q{row['id']} {row['title']}" + (f" (master: {row['reason']})" if row["reason"] else ""))
	if not rows:
		print(f"Q{n}: no similar questions")


def cmd_q_read(name, args):
	"""q-read N [--undo]: mark the latest master message of a question read or unread."""
	if not args or not re.fullmatch(r"[Qq]?[1-9][0-9]*", args[0]) or args[1:] not in ([], ["--undo"]):
		sys.exit("usage: master.py q-read N [--undo]")
	n, read = checks.item_number(args[0]), len(args) == 1
	access.current(_submod).set_question_read(n, read)
	print(f"Q{n} marked as {'read' if read else 'unread'}")


def cmd_q_topic(name, args):
	"""q-topic [--project NAME] | q-topic N "LABEL": list every topic ever used, or set the topic of a question.
	REUSE a topic of the project; --new-topic only when none fits."""
	new_topic = "--new-topic" in args
	if new_topic:
		args.remove("--new-topic")
	project = options._opt(args, "--project")
	from smk.ledger import question_topics
	if args[:1] == ["--merge"] and len(args) == 3 and not new_topic:
		print(for_master(question_topics, _submod).merge(args[1], args[2], access.current(_submod)._project_arg(project)))
	elif not args:
		print(for_master(question_topics, _submod).listing(access.current(_submod)._project_arg(project) if project else None))
	elif project or len(args) != 2 or not re.fullmatch(r"[Qq]?[1-9][0-9]*", args[0]):
		sys.exit('usage: master.py q-topic [--project NAME] | q-topic N "LABEL" [--new-topic] | q-topic --merge OLD NEW [--project NAME]')
	else:
		ledger, n = access.current(_submod), checks.item_number(args[0])
		if ledger.ledger_mode() and n not in ledger.question_threads(ledger.ledger_events(False)):
			archived = n in ledger.question_threads(ledger.archived_question_events())
			sys.exit(f"Q{n} is archived: its topic cannot be changed" if archived else f"Q{n} not found")
		label = args[1]
		if ledger.ledger_mode() and label.strip():
			topics = for_master(question_topics, _submod)
			thread = ledger.question_threads(ledger.ledger_events(False))[n]
			label = topics.reuse(topics.topic_arg(label), thread.get("project_id"), thread.get("project"), new_topic)
		ledger.chat_write("set", n, topic=label)


def cmd_q_list(name, args):
	"""q-list [--all|--master] [--full] [--project NAME | --unassigned]: the open questions."""
	project = options._opt(args, "--project")	# 10.9.0
	if ((project and "--unassigned" in args) or ("--master" in args and "--all" in args)
	        or set(args) - {"--unassigned", "--master", "--full", "--all"}):
		sys.exit("usage: master.py q-list [--all|--master] [--full] [--project NAME | --unassigned]")
	ledger = access.current(_submod)
	ledger.q_list("--all" in args, "--full" in args, ledger._project_arg(project) if project else None, unassigned="--unassigned" in args, master="--master" in args)


def cmd_q_promises(name, args):
	"""q-promises [--project NAME]: questions with an announced message which no open task will send."""
	project = options._opt(args, "--project")
	if args:
		sys.exit("usage: master.py q-promises [--project NAME]")
	ledger = access.current(_submod)
	ledger.q_promises(ledger._project_arg(project) if project else None)


def cmd_q_asked(name, args):
	"""q-asked N [--reason TEXT]: record that the author was asked."""
	if not args:
		return table.NO_MATCH
	reason = options._opt(args, "--reason")	# 10.2.0
	if len(args) != 1:
		sys.exit('usage: master.py q-asked N [--reason "why asked again"]')
	access.current(_submod).q_asked(checks.item_number(args[0]), reason)


def cmd_q_answer(name, args):
	"""q-answer N [--date D] [--type T] [--] ANSWER TEXT: record the author's answer."""
	if len(args) < 2:
		return table.NO_MATCH
	literal = []
	if "--" in args:	# everything after a bare `--` is the answer text, even when it starts with a dash or names an option
		cut = args.index("--")
		args, literal = args[:cut], args[cut + 1:]
	date = options._opt(args, "--date")
	ledger = access.current(_submod)
	chosen = options._opt(args, "--chosen")
	prompt = options._opt(args, "--prompt")
	root = options._opt(args, "--root")
	revision = options._opt(args, "--revision")
	root_revision = options._opt(args, "--root-revision")
	if root and not (revision and root_revision and prompt):
		sys.exit("A merged answer requires --prompt, --revision and --root-revision")
	atype = ledger.check_choice(options._opt(args, "--type"), ledger.ANSWER_TYPES, "--type")	# 10.2.0
	text = _message_text(args[1:], literal)
	if not text.strip() or not args:
		sys.exit("usage: master.py q-answer N [--date D] [--type T] [--] ANSWER TEXT")
	ledger.q_answer(checks.item_number(args[0]), text, date, atype, chosen=chosen, prompt=prompt,
	                root=checks.item_number(root) if root else None, revision=checks.item_number(revision) if revision else None,
	                root_revision=checks.item_number(root_revision) if root_revision else None)


def cmd_q_said(name, args):
	"""q-said N [--] WORDS: record the author's words from chat as the answer."""
	words = args[2:] if args[1:2] == ["--"] else args[1:]
	if not words:
		return table.NO_MATCH
	from smk.cli import said
	said.record(access.current(_submod), checks.item_number(args[0]), " ".join(words))


def cmd_q_handled(name, args):
	"""q-handled N[,N] [NOTE]: acknowledge answers after acting on them."""
	if not args or not re.fullmatch(r"[Qq]?[1-9]\d*(?:,[Qq]?[1-9]\d*)*", args[0]):
		sys.exit("usage: master.py q-handled N[,N] [NOTE]")
	access.current(_submod).q_handled(dict.fromkeys(checks.item_number(n) for n in args[0].split(",")), " ".join(args[1:]))


def cmd_q_done(name, args):
	"""q-done N [REASON]: close a question without an answer."""
	reason = args[2:] if args[1:2] == ["--"] else args[1:]
	reason = " ".join(reason).strip()
	if reason and not reason.lower().startswith("closed by the master"):
		reason = "Closed by the master: " + reason	# the reason stays visible in q-show, q-history and the closed list
	access.current(_submod).q_answer(checks.item_number(args[0]), reason or "closed", track=False, closure="master")


def cmd_history(name, args):
	"""q-history N | t-history N: all stored events of one question or task."""
	if not args or not args[0].lstrip("QqTt").isdigit():
		return table.NO_MATCH
	n = int(args.pop(0).lstrip("QqTt"))
	if args:
		sys.exit(f"usage: master.py {name} N")
	access.current(_submod).item_history(name[0], n)


def cmd_reopen(name, args):
	"""q-reopen N [options] ["DETAILS"] | t-reopen N [--reason R] [--note TEXT]: reopen a closed item."""
	k = name[0]
	if not args or not args[0].lstrip(k + k.upper()).isdigit():
		return table.NO_MATCH
	n = int(args.pop(0).lstrip(k + k.upper()))
	literal, skip = [], None
	if k == "q":
		args, literal = _split_literal(args)
		skip = text_guard.skip_reason(args)
	no_answer = k == "q" and _flag(args, text_guard.NO_ANSWER)
	reason, note = options._opt(args, "--reason"), options._opt(args, "--note")	# 10.2.0
	pictures = options._picture_args(args, 'usage: master.py q-reopen N [--picture PATH ...] ["DETAILS"]') if k == "q" else []
	if no_answer and not args and not literal:
		sys.exit('q-reopen --no-answer-needed needs a text: q-reopen N --no-answer-needed -- "TEXT"')
	if k == "q" and pictures and not args and not literal:
		access.current(_submod).item_reopen(k, n, reason, note, pictures=pictures)
		return
	if k == "q" and (args or literal):
		default = options._opt(args, "--default")
		text = _message_text(args, literal)
		if not text.strip() or any(x.startswith("--") for x in args):
			sys.exit('usage: master.py q-reopen N [--default TEXT] [--picture PATH ...] "DETAILS"')
		_refuse_stray(args, literal)
		text_guard.refuse_options(text, (*text_guard.QUESTION, "--reason"), 'q-reopen N [--default a] -- "DETAILS"')
		text_guard.answer_check(text, n, asks=True, no_answer=no_answer, default=default, how="reopen")
		skipped = text_guard.button_check(text, n, reason=skip)
		access.current(_submod).item_reopen(k, n, reason, note, text=text, default=default, pictures=pictures, no_answer=no_answer)
		text_guard.written(n, skipped=skipped)
		if no_answer:
			access.current(_submod).say_no_answer(n)
		return
	if args:
		sys.exit(f"usage: master.py {name} N [--reason {'|'.join(access.current(_submod).REWORK_REASONS)}] [--note TEXT]")
	ledger = access.current(_submod)
	ledger.item_reopen(k, n, ledger.check_choice(reason, ledger.REWORK_REASONS, "--reason") if k == "t" else reason, note)


def cmd_t_trace(name, args):
	"""t-trace N [--md|--json]: the whole stored history of one task."""
	from smk.ledger import task_trace
	for_master(task_trace, _submod).command(args)


def cmd_show(name, args):
	"""q-show N [--full] | t-show N: one question or task with its facts; a question shows its last 3 messages unless --full."""
	full = name == "q-show" and "--full" in args
	if full:
		args = [a for a in args if a != "--full"]
	if len(args) != 1 or not args[0].lstrip("QqTt").isdigit():
		return table.NO_MATCH
	access.current(_submod).item_show(name[0], int(args[0].lstrip("QqTt")), full=full)	# T80


def cmd_ledger_field(name, args):
	"""t-set | t-spend | t-link: one ledger field of a task."""
	access.current(_submod).ledger_field_cmd(name, args)


def cmd_report(name, args):
	"""report [--daily|--weekly|--monthly|--days D] [--by X] [--metric M] [--top N] [--md]: what consumes tokens, time and spend."""
	from smk.usage import reporting
	from smk.dashboard import metrics_runs
	for_master(reporting, _submod).report_cmd(args, lambda *rows: metrics_runs.cohort_runs(*rows))


def cmd_ledger_stats(name, args):
	"""ledger-stats: counts of the ledger."""
	access.current(_submod).ledger_stats()


def cmd_ledger_copies(name, args):
	"""ledger-copies [--check | --restore OUT [--only KEY]]: the projects' own copies of the ledger."""
	if not args or args == ["--check"]:
		sys.exit(access.current(_submod).ledger_copies(check_only=bool(args)))
	if len(args) not in (2, 4) or args[0] != "--restore" or args[2:3] not in ([], ["--only"]):
		return table.NO_MATCH
	sys.exit(access.current(_submod).ledger_copies(out=args[1], only=args[3] if args[3:] else None))


def cmd_state_rebuild(name, args):
	"""state-rebuild --to FOLDER: write the state folder files back from the facts in the ledger into a new or empty folder."""
	if len(args) != 2 or args[0] != "--to" or not args[1]:
		return table.NO_MATCH
	access.current(_submod)
	from smk.upkeep import facts
	from smk.session import home
	from smk.session import work_zone
	folder = os.path.abspath(os.path.expanduser(args[1]))
	work_zone.require(folder, "state-rebuild --to", inside_projects=True)
	names = facts.rebuild(home.STATE, folder)
	print("state-rebuild: %s" % ("wrote %s into %s" % (", ".join(names), folder) if names else "the ledger holds no facts; nothing written"))
	print("state-rebuild: the ledger holds no messages; the inbox is not rebuilt and starts empty in that folder")


def cmd_ledger_import(name, args):
	"""ledger-import: read the older question and task files into the ledger."""
	access.current(_submod).ledger_import()


def cmd_q_note(name, args):
	"""q-note N[,N] | q-note N --picture PATH [--picture PATH ...]: demo turn-log text, or attach pictures to one open question."""
	if not args:
		return table.NO_MATCH
	usage = "usage: master.py q-note N[,N] | q-note N --picture PATH [--picture PATH ...]"
	pictures = options._picture_args(args, usage)
	if pictures:
		if len(args) != 1 or not re.fullmatch(r"[Qq]?[0-9]+", args[0]):
			sys.exit(usage)
		access.current(_submod).q_add_pictures(checks.item_number(args[0]), pictures)
	else:
		options.q_note([int(x) for x in re.findall(r"\d+", " ".join(args))])


_T_ADD = ("--title", "--source", "--added", "--category", "--batch", "--project", "--only-provider", "--on", "--after", "--question",
          "--pref-provider", "--pref-model", "--importance", "--est")
_T_DONE = ("--quiet-questions", "--date", "--outcome", "--superseded-by", "--duplicate-of", "--note", "--checks", "--open", "--kept",
           "--consolidated", "--auto-size",
           "--run-id")


def cmd_t_add(name, args):
	"""t-add --title T [options] "TASK": add an open task."""
	usage = 'usage: master.py t-add --title "short title" [--source S] [--added YYYY-MM-DD] [--category C] [--batch ID] [--project NAME] [--only-provider PROVIDER] [--on DEPENDENCIES | --after DEPENDENCIES] [--est DURATION] [--question N] "task"'
	literal = None
	if "--" in args:	# everything after a bare "--" is task text, even if it starts with "-"
		k = args.index("--")
		literal, args = args[k + 1:], args[:k]
	title, source, added = options._opt(args, "--title", usage=usage), options._opt(args, "--source", "user", usage), options._opt(args, "--added", usage=usage)
	category, batch = options._opt(args, "--category", usage=usage), options._opt(args, "--batch", usage=usage)	# 10.2.0
	project = options._opt(args, "--project", usage=usage)	# 10.9.0
	project = access.current(_submod)._project_arg(project) if project else None
	only_provider = options._opt(args, "--only-provider", usage=usage)
	if "--on" in args and "--after" in args:
		sys.exit(usage)
	after = options._opt(args, "--on" if "--on" in args else "--after", usage=usage)
	question = options._opt(args, "--question", usage=usage)
	if question is not None:
		if not re.fullmatch(r"[Qq]?[1-9][0-9]*", question):
			sys.exit("usage: --question needs one question number")
		question = checks.item_number(question)
	ledger = access.current(_submod)
	from smk.ledger import progress
	settings = progress.preferences(options._opt(args, "--pref-provider", usage=usage), options._opt(args, "--pref-model", usage=usage))
	importance = options._opt(args, "--importance", usage=usage)
	if importance is not None:
		settings["importance"] = progress.priority(importance)
	est = options._opt(args, "--est", usage=usage)
	if est and not re.fullmatch(r"[0-9][0-9a-zA-Z.]*", est):
		sys.exit("usage: --est needs a duration such as 30m or 2h")
	if only_provider and ledger._only_provider_arg(only_provider) == "none":
		sys.exit("usage: --only-provider needs a provider id (none only clears it with t-set)")
	only_provider = ledger._only_provider_arg(only_provider) if only_provider else None
	if literal is not None:
		args = args + literal
		if not args or not title:
			sys.exit(options.missing_args_text(usage, title, args, "task text"))
	elif not args or not title or args[0].startswith("-"):
		sys.exit(options.missing_args_text(usage, title, args, "task text"))
	_check_lengths(("title", title, bounds.TITLE_MAX), ("task text", " ".join(args), bounds.TEXT_MAX))
	text_guard.refuse_options(" ".join(args), _T_ADD, 't-add --title T [options] -- "TEXT"')
	with progress.command(**settings):
		ledger.t_add(" ".join(args), title, source, added, ledger.check_choice(category, ledger.T_CATEGORIES, "--category"), batch, project, only_provider, after=after, est=est, question=question)


def cmd_t_topic(name, args):
	"""t-topic N "LABEL": set the topic of a task; "" removes it. REUSE a topic of the project; --new-topic only when none fits."""
	new_topic = "--new-topic" in args
	if new_topic:
		args.remove("--new-topic")
	if len(args) != 2 or not re.fullmatch(r"[Tt]?[1-9][0-9]*", args[0]):
		sys.exit('usage: master.py t-topic N "LABEL" [--new-topic]')
	access.current(_submod).t_topic(checks.item_number(args[0]), args[1], new_topic)


def cmd_t_list(name, args):
	"""t-list [--all] [--full | --flat] [--paused] [--project NAME | --unassigned] [--only-provider P]: the open tasks."""
	project = options._opt(args, "--project")	# 10.9.0
	only_provider = options._opt(args, "--only-provider")
	state = options._opt(args, "--state")
	if state is not None and (state != "open" or "--all" in args):
		sys.exit("t-list: --state open selects open tasks; use --all for closed tasks too")
	if "--active" in args and "--paused" in args:
		sys.exit("t-list: --active and --paused exclude each other")
	if project and "--unassigned" in args:
		sys.exit("usage: master.py t-list [--all] [--full | --flat] [--paused] [--project NAME | --unassigned] [--only-provider PROVIDER]")
	from smk.upkeep import batch
	ledger = access.current(_submod)
	ledger.t_list("--all" in args, "--full" in args, ledger._project_arg(project) if project else None,
	       paused_only="--paused" in args, unassigned="--unassigned" in args,
	       only_provider=ledger._only_provider_arg(only_provider) if only_provider else None, flat="--flat" in args,
	       active="--active" in args, no_prerelease="--no-prerelease" in args, joint=batch.task_notes())


def cmd_t_provider_check(name, args):
	"""t-provider-check --provider P N[,N]: exit 1 with the reason when P may not run one of the tasks (bound to another provider, or blocked)."""
	provider = options._opt(args, "--provider")
	if not provider or len(args) != 1 or not re.fullmatch(r"[Tt]?\d+(,[Tt]?\d+)*", args[0]):
		sys.exit("usage: master.py t-provider-check --provider PROVIDER N[,N]")
	for n in [int(x.lstrip("Tt")) for x in args[0].split(",")]:
		ok, why = access.current(_submod).task_provider_check(n, provider.strip().lower())
		if not ok:
			sys.exit(why)
	print("ok")


def cmd_project_label(name, args):
	"""t-project N[,N] NAME: set the project label of tasks."""
	access.current(_submod).project_cmd(name, args)


def cmd_push_record(name, args):
	"""push-record HASH: count one push in the daily push counter."""
	if len(args) != 1:
		sys.exit("usage: master.py push-record HASH")
	access.current(_submod).push_record(args[0])


def cmd_push_check(name, args):
	"""push-check [--limit N]: exit 1 when the next push would exceed the daily limit."""
	lim = options._opt(args, "--limit")
	if args:
		sys.exit("usage: master.py push-check [--limit N]   (exit 1 when the next push would exceed the daily limit)")
	sys.exit(access.current(_submod).push_check(lim))


def cmd_t_prerelease(name, args):
	"""t-prerelease N [NOTE]: finished, waits for the release commit."""
	found, args = options._read(args, ("--quiet-questions",))
	quiet = options._quiet(found.get("--quiet-questions"))
	if not args or not args[0].lstrip("Tt").isdigit():
		sys.exit("usage: master.py t-prerelease N [NOTE]")
	access.current(_submod).t_prerelease(int(args[0].lstrip("Tt")), " ".join(args[1:]), quiet=quiet)


def cmd_t_postrelease(name, args):
	"""t-postrelease N [NOTE]: paused until the next release is completed."""
	if not args or not args[0].lstrip("Tt").isdigit():
		sys.exit("usage: master.py t-postrelease N [NOTE]")
	access.current(_submod).t_postrelease(int(args[0].lstrip("Tt")), " ".join(args[1:]))


def cmd_t_block(name, args):
	"""t-block N --on "Q416,T271,version 11.5.0" [NOTE]: the task waits for each dependency."""
	on = options._opt(args, "--on")
	if not on or not args or not args[0].lstrip("Tt").isdigit():
		sys.exit('usage: master.py t-block N --on "Q416,T271,version 11.5.0" [NOTE]')
	access.current(_submod).t_block(int(args[0].lstrip("Tt")), on, " ".join(args[1:]))


def cmd_t_dep_done(name, args):
	"""Close one author action on the task's current wait."""
	if len(args) != 2 or not args[0].lstrip("Tt").isdigit() or not args[1]:
		sys.exit("usage: master.py t-dep-done N KEY")
	n, key = int(args[0].lstrip("Tt")), args[1]
	access.current(_submod).item_event("t", n, "dep_done", {"key": key})
	print(f"T{n} author action {key} closed")


def cmd_t_release(name, args):
	"""t-release [--project NAME | --all-projects] [--dry-run] [N[,N...]] [NOTE]: close pre-release tasks, reopen post-release tasks."""
	usage = "usage: master.py t-release [--project NAME | --all-projects] [--dry-run] [N[,N...]] [NOTE]"
	found, args = options._read(args, ("--quiet-questions", "--project"), ("--all-projects", "--dry-run"),
	                            missing={"--project": usage + "\n  --project requires a project name"})
	quiet = options._quiet(found.get("--quiet-questions"))
	project = found.get("--project")
	all_projects, dry_run = "--all-projects" in found, "--dry-run" in found
	if project is not None and all_projects:
		sys.exit(usage + "\n  --project and --all-projects are mutually exclusive")
	numbers = None
	if args and re.fullmatch(r"[Tt]?[0-9]+(,[Tt]?[0-9]+)*", args[0]):
		numbers = [int(n.lstrip("Tt")) for n in args.pop(0).split(",")]
	elif args and re.match(r"[Tt]?[0-9]+,", args[0]):
		sys.exit(usage + "\n  expected comma-separated task numbers")
	access.current(_submod).t_release(project, " ".join(args), numbers=numbers, all_projects=all_projects, dry_run=dry_run, quiet=quiet)


def cmd_t_pause(name, args):
	"""t-pause N [REASON] | t-pause --project NAME [REASON] | t-pause --unassigned [REASON] (and the same for t-resume): paused tasks stay open and are skipped by the task loop."""
	usage = ('usage: master.py t-pause N[,N] [TN ...] [REASON] | t-pause --project NAME [REASON] | t-pause --unassigned [REASON]' if name == "t-pause"
	         else 'usage: master.py t-resume N[,N] [N ...] | t-resume --project NAME | t-resume --unassigned')
	lg = access.current(_submod)
	numbered = r"[Tt]?[0-9]+(,[Tt]?[0-9]+)*,?"	# a word which names tasks
	unassigned = "--unassigned" in args
	args = [x for x in args if x != "--unassigned"]
	project = options._opt(args, "--project")
	if args and re.fullmatch(r"[Qq][0-9]+,?", args[0]):
		sys.exit(f"{name}: {args[0]} names a question, not a task. Nothing was changed.\n{usage}")
	if unassigned:
		if project is not None or (args and (name == "t-resume" or re.fullmatch(numbered, args[0]))):
			sys.exit(usage + "\n  --unassigned replaces N and --project")
		lg.t_pause_project(None, " ".join(args), resume=name == "t-resume", unassigned=True)
	elif project is not None:
		if (args and name == "t-resume") or (args and re.fullmatch(numbered, args[0])):
			sys.exit(usage + "\n  --project replaces N")
		lg.t_pause_project(project, " ".join(args), resume=name == "t-resume")
	else:
		numbers, spaced, joined = [], [], True	# spaced: numbers that could as well be the start of the reason
		while args and re.fullmatch(numbered, args[0]):
			word = args.pop(0)
			if not joined and word[:1] not in "Tt":
				spaced.append(word)
			numbers += [int(n.lstrip("Tt")) for n in word.split(",") if n]
			joined = word.endswith(",")
		if name == "t-pause" and (spaced or args and args[0].startswith(",")):	# a reason never pauses another task
			sys.exit(f"t-pause: is {(spaced or args)[0]!r} a task number or part of the reason? Nothing was paused. Quote the whole reason "
			         f'(t-pause 1 "2 days"), or name the tasks with commas or T (t-pause 1,2 REASON, t-pause 1 T2 REASON)\n{usage}')
		if not numbers or (name == "t-resume" and args):
			sys.exit(usage)
		numbers = list(dict.fromkeys(numbers))
		if len(numbers) == 1:
			lg.t_pause(numbers[0], " ".join(args)) if name == "t-pause" else lg.t_resume(numbers[0])
			return
		failed = []
		for n in numbers:	# one that cannot be paused does not stop the others
			try:
				lg.t_pause(n, " ".join(args)) if name == "t-pause" else lg.t_resume(n)
			except (KitError, SystemExit) as ex:
				failed.append(n)
				print(f"T{n}: {ex}", file=sys.stderr)
		if failed:
			sys.exit(f"{name}: failed for " + ", ".join(f"T{n}" for n in failed))


def cmd_t_amend(name, args):
	"""t-amend N "EXTRA INSTRUCTIONS": append to an open or paused task that is not started (original text kept)."""
	if len(args) < 2 or checks.item_number(args[0]) is None:
		return table.NO_MATCH
	k = args.index("--") if "--" in args else len(args)	# everything after a bare "--" is literal text
	options, text = args[1:k], args[1:k] + args[k + 1:]
	if not text or "-h" in options or "--help" in options:
		sys.exit('usage: master.py t-amend N "EXTRA INSTRUCTIONS"')
	access.current(_submod).t_amend(checks.item_number(args[0]), " ".join(text))


def cmd_t_status(name, args):
	"""t-status N "doing: ...": set the status text of a task."""
	if len(args) < 2:
		return table.NO_MATCH
	access.current(_submod).t_status(checks.item_number(args[0]), " ".join(args[1:]))


def _check_run(run_id, numbers):
	"""Refuse unless RUN_ID is the only registered run of its agent, ended as DONE and has exactly the tasks NUMBERS."""
	from smk.session import running	# this module also loads without the rest of the kit
	rows = [e for e in running.read_procs() if e.get("kind") == "agent"]
	run = next((e for e in rows if run_id and e.get("run_id") == run_id), {})
	if (run.get("outcome") != "DONE" or sorted(run.get("tasks") or ()) != sorted(numbers)
	    or sum(e.get("agent") == run.get("agent") for e in rows) != 1):
		raise KitError("t-done: the agent run %s was replaced, did not end as DONE or has other tasks; nothing closed" % run_id)


def cmd_t_done(name, args):
	"""Close a task, optionally recording the documents consolidated by the master."""
	if len(args) < 2:
		return table.NO_MATCH
	literal = None
	if "--" in args:	# 10.8.1: everything after a bare "--" is result text, even if it starts with "-"
		k = args.index("--")
		literal, args = args[k + 1:], args[:k]
	found, args = options._read(args, tuple(o for o in _T_DONE if o != "--auto-size"), ("--auto-size",), repeated=("--consolidated",))
	quiet = options._quiet(found.get("--quiet-questions"))
	auto_size = "--auto-size" in found
	date, outcome, note_opt = found.get("--date"), found.get("--outcome"), found.get("--note")
	sup, dup = found.get("--superseded-by"), found.get("--duplicate-of")	# 10.2.0
	checked, left, kept = found.get("--checks"), found.get("--open"), found.get("--kept")
	if "--kept" in args:
		sys.exit("t-done accepts only one --kept path")
	sources = found.get("--consolidated", [])
	rest = args[1:]
	if rest and rest[0].startswith("-"):
		sys.exit('usage: master.py t-done N "RESULT" [--note TEXT] [--date YYYY-MM-DD] [--outcome O] [--superseded-by M] [--duplicate-of M] [--checks TEXT] [--open TEXT] [--auto-size]\n'
		         f'  unknown flag: {rest[0]}')
	result_text = " ".join(rest + (literal or [])).strip()
	if note_opt:
		result_text = f"{result_text} — {note_opt}".strip(" —") if result_text else note_opt.strip()
	text_guard.refuse_options(" ".join(rest + (literal or [])), _T_DONE, 't-done N [--outcome O] -- "RESULT"')
	if not result_text:
		sys.exit('usage: master.py t-done N "RESULT" [--note TEXT] [--date YYYY-MM-DD] [--auto-size]\n  missing result text')
	numbers = list(dict.fromkeys(checks.item_number(n) for n in args[0].split(",")))
	ledger = access.current(_submod)
	ledger.t_done(numbers[0] if len(numbers) == 1 else numbers, result_text, date, ledger.check_choice(outcome, ledger.T_OUTCOMES, "--outcome"),
	       ledger.parse_tasks(sup)[0] if sup else None, ledger.parse_tasks(dup)[0] if dup else None,
	       auto_size=auto_size, checks=checked, left=left, kept=kept, consolidated=sources, quiet=quiet, condition=(lambda: _check_run(found["--run-id"], numbers)) if "--run-id" in found else None)


def cmd_t_tokens(name, args):
	"""t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]: tokens and time spent on tasks (manual entry)."""
	usage = ("usage: master.py t-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]\n"
	         "       correction: master.py t-tokens N [--agent A] --note REASON -- -TOKENS")
	literal = []
	if "--" in args:	# 10.8.1: a negative TOKENS (correction record) comes after a bare "--"
		k = args.index("--")
		literal, args = args[k + 1:], args[:k]
	kw = {k: options._opt(args, "--" + k, usage=usage) for k in ("model", "agent", "kind", "note", "seconds")}
	args = args + literal
	if len(args) != 2 or args[0].startswith("-") or (args[1].startswith("-") and not literal):
		sys.stderr.write(usage + "\n  missing or wrong: %s\n" % ("N and TOKENS" if len(args) < 2 else
		                 "extra arguments " + " ".join(args[2:]) if len(args) > 2 else "a negative TOKENS goes after a bare --"))
		sys.exit(2)
	ledger = access.current(_submod)
	ledger.task_tokens_add(ledger.parse_tasks(args[0]), ledger.parse_count(args[1], allow_negative=bool(literal)), agent=kw["agent"], model=kw["model"], agent_kind=kw["kind"], note=kw["note"],
	                seconds=ledger.parse_seconds(kw["seconds"]) if kw["seconds"] is not None else None)
