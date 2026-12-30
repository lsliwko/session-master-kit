"""Markdown entries of questions and tasks: field readers, project label, task text, amendments, editable tasks."""
import json
import os
import re
from smk.ledger import access
from smk.ledger import host
from smk.ledger import store


def _message_lines(text, indent="  "):
	"""Indent every continuation, including a final empty line, inside its Markdown field."""
	return ("\n" + indent).join((text + "\n").splitlines())


def _q_block(n, title, asked, board, where, question, default, project=None, tasks=None, pictures=None, topic="", approval=0, all_pictures=False):
	"""Markdown entry of an open question; `project` (10.9.0) adds the `- Project:` line below the header like a task entry,
	`tasks` (10.10.0) the `- Tasks: T1, T2` line of the tasks the question comes from."""
	dline = ("- Default (OK =): %s\n" % _message_lines(default)) if default else ""
	pline = ("- Project: %s\n" % project) if project else ""
	pline += ("- Tasks: %s\n" % tasks_text(tasks)) if tasks else ""
	pline += ("- Pictures: %s\n" % json.dumps(pictures)) if pictures else ""
	pline += ("- Approval options: %d\n" % approval) if approval else ""
	pline += "- All pictures: yes\n" if all_pictures else ""
	pline += ("- Topic: %s\n" % topic) if topic else ""
	return f"### Q{n} | {title}\n{pline}- Asked: {asked} (last: {asked})\n- Board: {board}\n- Where: {where}\n- Question: {_message_lines(question)}\n{dline}- Status: open\n"


def task_ids(value):
	"""Return the task numbers of a stored `task` field (None, one number or a list of numbers) as a list of ints, order kept."""
	if value in (None, "", []):
		return []
	out = []
	if isinstance(value, str):
		value = value.split(",")
	for x in (value if isinstance(value, (list, tuple)) else [value]):
		try:
			if int(x) not in out:
				out.append(int(x))
		except (TypeError, ValueError):
			continue
	return out


def tasks_text(value):
	"""Return 'T1, T2' for the task numbers of VALUE (see task_ids); '' when there are none."""
	return ", ".join("T%d" % n for n in task_ids(value))


def _with_tasks(block, tasks):
	"""Return the question entry `block` with a `- Tasks: T1, T2` line (replaced in place, else below the Project line or the header)."""
	line = "- Tasks: " + tasks_text(tasks)
	if q_field(block, "Tasks"):
		return re.sub(r"(?m)^- Tasks: .*$", lambda m: line, block, count=1)
	if q_field(block, "Project"):
		return re.sub(r"(?m)^(- Project: .*)$", lambda m: m.group(1) + "\n" + line, block, count=1)
	return re.sub(r"(?m)^### [TQ]\d+ .*?$", lambda m: m.group(0) + "\n" + line, block, count=1)


PROJECT_UNDECIDED = "(master decides)"	# label of a task or question added without a project: the master sets the real one


project_names = host.project_names


def label_key(label):
	"""Folder key of a task or question label; only for a registry of several folders."""
	lst = project_names()
	if lst:
		return lst.key(label)
	return label if label in host.up("PROJECTS").rows else "home"


def task_project(value=None):
	"""Target label only. Never use a task project as a checkout path."""
	implicit, name = value is None and not os.environ.get("MASTER_TASK_PROJECT"), None
	if value is None:
		key = host.up("PROJECTS").current() if host.up("PROJECTS") else "home"
		name = host.up("P").configured_project_name(host.up("CONFIG")) if key == "home" else None
		value = os.environ.get("MASTER_TASK_PROJECT") or name or (key if host.up("PROJECTS") else os.path.basename(host.up("PROJECT")))
	if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120 or len(value.strip().splitlines()) != 1 or "\0" in value:
		raise ValueError("project must be a single line of 1 to 120 characters")
	lst = project_names()
	if lst and implicit and not name and value == os.path.basename(host.up("PROJECT")):
		return lst.label(lst.row_of_key("home"))	# the folder's name may be shared with another project
	if not lst or value.strip() == PROJECT_UNDECIDED or implicit and name:
		return value.strip()	# the home's own name needs no look-up: its ID is home whatever else claims the label
	return lst.require(value.strip())


def _named_home_owner(value):
	"""Give an implicit home label the home ID even if that label is also another project's ID."""
	if (value is None and host.up("PROJECTS") and host.up("PROJECTS").current() == "home"
	        and not os.environ.get("MASTER_TASK_PROJECT") and host.up("P").configured_project_name(host.up("CONFIG"))):
		return {"project_id": "home"}
	return {}


def dashboard_task_project():
	"""Keep the unassigned choice as the dashboard default until a home name is configured."""
	return task_project() if host.up("P").configured_project_name(host.up("CONFIG")) else PROJECT_UNDECIDED


def _with_project(block, project):
	"""Return the task or question entry `block` with its `- Project:` line set to `project` (replaced in place, else below the header)."""
	line = "- Project: " + project
	# A verbatim import can already have the field. Keep its original position.
	if q_field(block, "Project"):
		return re.sub(r"(?m)^- Project: .*$", lambda m: line, block, count=1)
	# Keep Status, Tokens, Ledger and Result contiguous for existing readers.
	return re.sub(r"(?m)^### [TQ]\d+ .*?$", lambda m: m.group(0) + "\n" + line, block, count=1)


def _task_text(text):
	"""Indent continuations so multiline descriptions stay inside the Task field."""
	return "\n  ".join(text.splitlines())


def _t_block(n, title, added, source, task):
	"""Return the markdown entry of a new open task."""
	return f"### T{n} | {title}\n- Added: {added}\n- Source: {source}\n- Task: {_task_text(task)}\n- Status: open ({added})\n"


AMEND_KEY = "Extra instructions"	# field of the text appended by t-amend; the Task field keeps the original text


def _with_amendment(block, date, text):
	"""Task block with one more `- Extra instructions:` line above the Status line."""
	line = f"- {AMEND_KEY}: ({date}) {_task_text(text)}\n"
	return re.sub(r"(?m)^- Status: ", lambda m: line + m.group(0), block, count=1)


def _raw_with_edits(kind, fact):
	"""The verbatim text of an imported entry with the title and text it has now; every other line stays."""
	raw, task = fact["raw"], kind == "t"
	title, text = fact.get("title"), fact.get("text")
	if title is not None and title != q_title(raw):
		head, end, rest = raw.partition("\n")
		raw = head.partition("|")[0] + "| " + title + end + rest
	old_text = _question_text(raw, "Task" if task else "Question")
	if task and not fact.get("text_set"):
		old_text = q_field(raw, "Task")	# an import records the first line alone
	if text is not None and text != old_text:
		line = "- Task: " + _task_text(text) if task else "- Question: " + _message_lines(text)
		raw = re.sub(r"(?m)^- %s:.*(?:\n[ \t].*)*" % ("Task" if task else "Question"), lambda m: line, raw, count=1)
	default = None if task else fact.get("default")
	old = re.search(r"(?m)^- Default \(OK =\): (.*)$", raw)
	if default is not None and default != (old[1].strip() if old else ""):
		line = "- Default (OK =): %s\n" % default.splitlines()[0] if default else ""
		if old:
			raw = re.sub(r"(?m)^- Default \(OK =\):.*\n?", lambda m: line, raw, count=1)
		elif line:
			raw = raw.replace("\n- Status:", "\n" + line + "- Status:", 1)
	return raw


def amendment_count(block):
	"""Number of t-amend additions in a task block."""
	return len(re.findall(r"(?m)^- " + AMEND_KEY + ": ", block))


_SIMILAR_SKIP = frozenset("add and are bug but can fix for from has have into new not now one should task that the then this use when will with".split())


def _words(text):
	"""Set of lower-case words of 3 or more characters, without filler words."""
	return set(re.findall(r"\w{3,}", str(text).lower())) - _SIMILAR_SKIP


def similar_tasks(title, task, entries, limit=3):
	"""[(number, title)] of the task blocks ENTRIES whose words overlap the new TITLE or TITLE + TASK text, best first.

	Similar: at least 2 shared title words that are half of the shorter title, or at least 3 shared words of title and
	text that are half of the shorter text."""
	new_title, new_all = _words(title), _words(title + " " + task)
	plain = lambda s: re.findall(r"\w+", s.lower())
	found = []
	for e in entries:
		old_title = _words(q_title(e))
		old_all = old_title | _words(_question_text(e, "Task"))
		best = 1.0 if plain(title) and plain(title) == plain(q_title(e)) else 0.0	# the same title, also a single word
		for a, b, need in ((new_title, old_title, 2), (new_all, old_all, 3)):
			shared = len(a & b)
			if shared >= need and shared * 2 >= min(len(a), len(b)):
				best = max(best, shared / min(len(a), len(b)))
		if best:
			found.append((-best, t_num(e), q_title(e)))
	return [(n, t) for _, n, t in sorted(found)[:limit]]


def editable_task_ids(imported_paused=False, *, events=None, started=None):
	"""Exclude previous work even after a task is paused, marked idle or reopened. With imported_paused a task that
	ledger-import read as PAUSED counts as not started."""
	ids = set()
	idle = ("open", "idle")
	for ev in store.ledger_events(False) if events is None else events:
		if ev.get("kind") != "t" or not str(ev.get("id")).isdigit():
			continue
		n, event = int(ev["id"]), ev.get("event")
		if event == "add":
			status = q_field(ev.get("raw") or "", "Status")
			if not status or status.lower().startswith(idle + (("paused",) if imported_paused and ev.get("imported") else ())):
				ids.add(n)
		elif event in ("done", "prerelease", "reopen", "tokens", "spend", "check", "size") or (
			event == "status" and not str(ev.get("text")).lower().startswith(
				idle + (("paused",) if imported_paused and ev.get("imported") else ()))):
			ids.discard(n)
	if ids:
		from smk.ledger import progress
		ids.difference_update(progress.started_ids() if started is None else started)
	return ids


def not_started_task_ids():
	"""Open or paused tasks without any recorded work: editable_task_ids() minus the tasks of a registered agent."""
	return editable_task_ids(imported_paused=True) - _agent_task_ids()


def _agent_task_ids():
	"""Task numbers that have an agent in the process registry or its archives."""
	from smk.ledger import task_trace
	return {int(str(t).lstrip("Tt")) for e in access.for_host(task_trace, host)._all_procs() for t in e.get("tasks") or []
	        if str(t).lstrip("Tt").isdigit()}


def _amend_refusal(n):
	"""Message for a task that t-amend must not change."""
	return f"T{n} has already started or finished: t-amend only changes a task that is not started; add a new task with t-add"


def q_field(e, name):
	"""Return the text of the `- NAME:` line of the entry E, or ''."""
	m = re.search(r"(?m)^- " + name + r": (.*)$", e)
	return m.group(1).strip() if m else ""


def _with_topic(block, topic):
	"""Replace or clear the topic in the Markdown view."""
	block = re.sub(r"(?m)^- Topic: .*(?:\n|$)", "", block, count=1)
	if not topic:
		return block
	heading, _, body = block.partition("\n")
	return heading + "\n- Topic: " + topic + "\n" + body


def _question_text(e, field="Question"):
	"""Read the Question or Answer field, including indented continuation lines."""
	m = re.search(r"(?m)^- " + field + r": (.*(?:\n[ \t].*)*)", e)
	if m and field in ("Question", "Answer"):
		return re.sub(r"\n(?:  |[ \t])", "\n", m[1])
	return "\n".join(line.strip() for line in m.group(1).splitlines()) if m else ""


def q_title(e):
	"""Return the title of the markdown entry E."""
	return e.split("\n", 1)[0].split("|", 1)[1].strip()


def t_num(e):
	"""Return the task number of the markdown entry E."""
	return int(re.match(r"### T(\d+) ", e).group(1))


def entry_project(e):
	"""Project label of a question/task entry (10.9.0); entries without a `- Project:` line belong to the default project."""
	if host.up("PROJECTS"):
		return q_field(e, "Project ID") or "home"
	return q_field(e, "Project") or task_project(None)


def entry_label(e):
	"""What `--project` is compared with: the listed name with a list of project names, else entry_project."""
	lst = project_names()
	return lst.read(q_field(e, "Project"), q_field(e, "Project ID")) if lst else entry_project(e)


def scope_label(e):
	"""Like entry_label; without a list and a registry the stored label, "" for an entry without one."""
	return entry_label(e) if project_names() or host.up("PROJECTS") else q_field(e, "Project")
