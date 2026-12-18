"""Markdown views generated from the ledger: head, hash check, write, load and save of the questions and tasks files."""
import json
import os
import re
import shutil
import sys
from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import replay
open = PC.text_open  # text files are UTF-8 on every OS


def question_task_waits(dependencies=None):
	"""Map each open question to its waiting tasks and the dependencies that would remain after answering it."""
	if dependencies is None:
		dependencies = {}
		t_load(dependencies=dependencies)
	result = {}
	for n, wait in sorted(dependencies.items()):
		for q in wait["questions"]:
			result.setdefault(q, []).append({"task_id": n, "remaining": [ref for ref in wait["remaining"] if ref != f"Q{q}"],
			                                "paused": wait["paused"], **({"project_id": wait["project_id"]} if "project_id" in wait else {})})
	return result


def _read_markdown(path):
	"""Return the text of a questions/tasks markdown file with CRLF line ends (an editor or a checkout on Windows) turned into LF."""
	with store._open_read(path, newline="", encoding="utf-8") as f:
		return f.read().replace("\r\n", "\n")


def _view_head(path, default):
	"""Return the part of a markdown view above its "## Open" heading (`default` when the view does not exist)."""
	try:
		return _read_markdown(path).partition("\n## Open\n")[0].rstrip("\n") + "\n"
	except FileNotFoundError:
		return default


def _sha_file(path):
	"""Return the SHA-256 hex digest of a file's bytes, or None when the file does not exist."""
	import hashlib
	try:
		with store._open_read(path, "rb") as f:
			return hashlib.sha256(f.read()).hexdigest()
	except FileNotFoundError:
		return None


def _views_file():
	"""Return the file that stores the hashes of the generated markdown views."""
	return places.ledger_path() + ".views.json"


def view_check(kind):
	"""Warn (once per command) when a markdown view was edited by hand since it was last generated."""
	path = places.q_path() if kind == "q" else places.t_path()
	known = host.up("_read_json")(_views_file(), {}).get(os.path.abspath(path))
	cur = _sha_file(path)
	if known and cur and cur != known and ("view", path) not in store._LEDGER_WARNED:
		store._LEDGER_WARNED.add(("view", path))
		print(f"WARNING: {places.rel_repo(path)} was edited by hand; it is a view of the ledger and the next q-*/t-* write regenerates it "
		      f"(your copy is kept as {os.path.basename(path)}.hand-edit.bak). Use the q-*/t-* commands, not the editor.", file=sys.stderr)


def write_view(kind):
	"""Atomically regenerate the markdown view from the ledger under the co-located ledger flock."""
	def _do_write():
		"""Regenerate the view file of KIND from the ledger (keeps a backup copy when the file was edited by hand)."""
		path, headdef, tail = (places.q_path(), Q_HEAD, "Answered") if kind == "q" else (places.t_path(), T_HEAD, "Done")
		events = store.ledger_events()
		author = {} if kind == "q" else None
		opn, closed = replay.ledger_replay(kind, events, author=author)
		text = _view_head(path, headdef) + "\n## Open\n\n" + "\n".join(opn) + f"\n## {tail}\n\n" + "\n".join(closed)
		if author:
			text += "\n## From author\n\n" + "\n".join(author.values())
		views = host.up("_read_json")(_views_file(), {})
		key = os.path.abspath(path)
		cur = _sha_file(path)
		if views.get(key) and cur and cur != views[key]:
			view_check(kind)
			shutil.copyfile(path, path + ".hand-edit.bak")
		store._atomic_write_bytes(path, text.encode("utf-8"))
		views[key] = _sha_file(path)
		store._atomic_write_bytes(_views_file(), (json.dumps(views, indent=1) + "\n").encode("utf-8"))
	store._with_ledger_lock(_do_write)
	if kind == "q" and any(ev.get("kind") == "t" and ev.get("on") for ev in store.ledger_events(False)):	# tasks wait for questions: their Status follows
		write_view("t")


def ledger_hint():
	"""Markdown present, ledger missing: one hint line."""
	if not os.path.exists(places.ledger_path()) and (os.path.exists(places.q_path()) or os.path.exists(places.t_path())):
		print("LEDGER: questions/tasks markdown exists but there is no ledger (%s): run `master.py ledger-import` once "
		      "(keeps backups; until then the markdown files are edited directly)" % places.rel_repo(places.ledger_path()), file=sys.stderr)


def _field_date(e, name):
	"""Return the first YYYY-MM-DD date in the field NAME of the entry E, or None."""
	m = re.search(r"(\d{4}-\d{2}-\d{2})", entries.q_field(e, name))
	return m.group(1) if m else None


# ---- open-questions file (numbered, board + marker coordinates, date asked, status; master re-asks the oldest) ----
Q_HEAD = ("# Questions\n\n"
          "Numbered; each entry: question, board + marker coordinates, date asked, status. Master: after every closed demo re-ask the next one\n"
          "(`master.py q-list` shows ASK NEXT = least recently asked), then `q-asked N`; when the user answers: `q-answer N \"answer\"`\n"
          "(moves it to Answered). New: `q-add --board B --where \"x,y\" --title T \"question\"`. Edit by hand is fine; keep the `### Q<n> | title` headers.\n"
          "EVERY unanswered user question lives here with its Q number: q-add BEFORE asking (chat, demo,\n"
          "review README, agent QUESTIONS), name it by number, q-answer when answered. Each entry self-contained: what, where, options, review path.\n")


Q_HEAD = host.up("CONFIG").get("questions_head") or Q_HEAD	# 10.0.0: head of a NEW questions view (an existing file keeps its own head)


def q_load():
	"""Return (head, open entries, answered entries) of the questions, from the ledger or the legacy markdown file."""
	if places.ledger_mode():
		view_check("q")
		opn, ans = replay.ledger_replay("q", store.ledger_events())
		return _view_head(places.q_path(), Q_HEAD), opn, ans
	return _legacy_q_load()


def _legacy_q_load(path=None):
	"""Return (head, open entries, answered entries) parsed from the questions markdown file."""
	try:
		text = _read_markdown(path or places.q_path())
	except FileNotFoundError:
		text = Q_HEAD
	head, _, rest = text.partition("\n## Open\n")
	open_txt, _, ans_txt = rest.partition("\n## Answered\n")
	split = lambda t: [x.strip("\n") + "\n" for x in re.split(r"(?m)^(?=### Q\d+ )", t) if x.startswith("### Q")]
	return head.rstrip("\n") + "\n", split(open_txt), split(ans_txt)


def q_save(head, opn, ans):
	"""Persist the questions: in ledger mode regenerate the markdown view, otherwise rewrite the questions file directly."""
	if places.ledger_mode():	# 9.9.0: the events were appended before; the file is regenerated from the ledger
		write_view("q")
		return
	store.master_only_write(places.rel_repo(places.q_path()))
	with open(places.q_path(), "w", newline="") as f:
		f.write(head + "\n## Open\n\n" + "\n".join(opn) + "\n## Answered\n\n" + "\n".join(ans))


# ---- open-tasks file (numbered tasks file in the repo, master-only, like the questions file) ----
T_HEAD = ("# Open tasks\n\n"
          "Numbered T<n>; written ONLY by the master session (hook + master.py). The master copies the user's TODO items in (`t-add`),\n"
          "marks progress (`t-status N \"doing: ...\"`) and closes them (`t-done N \"result\"`, moves to Done). Agents report to the master,\n"
          "never edit this file. `master.py t-list [--all] [--full]`. Each entry self-contained: what, source, status, where the work is.\n")


T_HEAD = host.up("CONFIG").get("tasks_head") or T_HEAD	# 10.0.0: head of a NEW tasks view


def t_load(active_waits=None, dependencies=None):
	"""Return (head, open entries, done entries), optionally including wait data from the same ledger replay."""
	if places.ledger_mode():
		view_check("t")
		opn, done = replay.ledger_replay("t", store.ledger_events(), active_waits=active_waits, dependencies=dependencies)
		return _view_head(places.t_path(), T_HEAD), opn, done
	return _legacy_t_load()


def _legacy_t_load(path=None):
	"""Return (head, open entries, done entries) parsed from the tasks markdown file."""
	try:
		text = _read_markdown(path or places.t_path())
	except FileNotFoundError:
		text = T_HEAD
	head, _, rest = text.partition("\n## Open\n")
	open_txt, _, done_txt = rest.partition("\n## Done\n")
	split = lambda t: [x.strip("\n") + "\n" for x in re.split(r"(?m)^(?=### T\d+ )", t) if x.startswith("### T")]
	return head.rstrip("\n") + "\n", split(open_txt), split(done_txt)


def t_save(head, opn, done):
	"""Persist the tasks: in ledger mode regenerate the markdown view, otherwise rewrite the tasks file directly."""
	if places.ledger_mode():
		write_view("t")
		return
	store.master_only_write(places.rel_repo(places.t_path()))
	with open(places.t_path(), "w", newline="") as f:
		f.write(head + "\n## Open\n\n" + "\n".join(opn) + "\n## Done\n\n" + "\n".join(done))
