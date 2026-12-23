"""Seed of the ledger from the markdown files (ledger-import)."""
import os
import re
import sys
from smk.base import platform_compat as PC
from smk.base import side_files
from smk.base.errors import KitError
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import replay
from smk.ledger import views
from smk.ledger import append
from smk.ledger import chat
open = PC.text_open  # text files are UTF-8 on every OS


def ledger_import():
	"""Seed the ledger from the existing markdown files (one add + the state events per item, "imported": true). No-op when the
	ledger already has events. The old files are kept as backups in the side folder (smk/base/side_files.py), in the state folder when
	every project has its own lists."""
	if store.ledger_events(False):
		print("ledger already has events: nothing imported")
		return
	problem = places.lost_ledger()
	if problem:
		raise KitError(problem)
	files = {k: p for k, p in (("q", places.import_list("q")), ("t", places.import_list("t"))) if os.path.exists(p)}
	if not files:
		print("no questions/tasks markdown to import")
		return
	backups = {}
	for k, p in files.items():
		backups[p] = views._keep(k, p, "home") if views._own_lists(k) else side_files.keep(p, "pre-ledger")
	evs = markdown_events(places.import_list("q"), places.import_list("t"))
	before = {p: views._read_markdown(p) for p in files.values()}
	if evs:
		append.ledger_append(evs)
	else:
		store.master_only_write(places.rel_repo(places.ledger_path()))
		os.makedirs(os.path.dirname(places.ledger_path()) or ".", exist_ok=True)
		open(places.ledger_path(), "ab").close()	# an empty ledger switches the project to ledger mode

	def report(p):
		"""Compare each regenerated file while its result is available."""
		if p in before and views._read_markdown(p) != before[p]:
			print(f"WARNING: {places.rel_repo(p)} differs from the old file after the import "
			      f"(the entries could not be rebuilt exactly); the old file is {backups[p]}", file=sys.stderr)
	views._write_views(files, report)
	for k, p in files.items():
		if p != (places.q_path() if k == "q" else places.t_path()):
			views._warn_former(p)
	print(f"imported {len(evs)} event(s) into {places.rel_repo(places.ledger_path())}; backups: {', '.join(backups.values())}")


def markdown_events(questions, tasks):
	"""Parse the supported Markdown format without dispatching commands or notifications."""
	evs = []
	_, qo, qa = views._legacy_q_load(questions)
	for e in sorted(qo + qa, key=replay.q_num):
		n = replay.q_num(e)
		a, l = chat.q_asked_dates(e)
		evs.append({"kind": "q", "id": n, "event": "add", "title": entries.q_title(e), "board": entries.q_field(e, "Board"), "where": entries.q_field(e, "Where"),
		            "asked": a if a != "?" else None, "text": entries._question_text(e), "default": host.up("q_default")(e) or None, "imported": True})
		if replay.q_attached_pictures(e):
			evs[-1]["pictures"] = replay.q_attached_pictures(e)
		if entries.q_field(e, "Topic"):
			evs[-1]["topic"] = entries.q_field(e, "Topic")
		if a != "?" and l != a:
			evs.append({"kind": "q", "id": n, "event": "asked", "date": l, "imported": True})
	for e in qa:	# closing events in the order of the Answered section, so the regenerated view keeps that order
		evs.append({"kind": "q", "id": replay.q_num(e), "event": "answer", "date": views._field_date(e, "Status"), "text": entries._question_text(e, "Answer"), "imported": True})
	_, to, td = views._legacy_t_load(tasks)
	for e in sorted(to + td, key=entries.t_num):
		n = entries.t_num(e)
		evs.append({"kind": "t", "id": n, "event": "add", "title": entries.q_title(e), "added": views._field_date(e, "Added"), "source": entries.q_field(e, "Source"),
		            "text": entries.q_field(e, "Task"), "project": entries.q_field(e, "Project") or None, "imported": True})
		st = entries.q_field(e, "Status")
		if e not in td:
			m = re.match(r"(.*) \((\d{4}-\d{2}-\d{2})\)$", st)
			if m and not (m.group(1) == "open" and m.group(2) == views._field_date(e, "Added")):
				evs.append({"kind": "t", "id": n, "event": "status", "date": m.group(2), "text": m.group(1), "imported": True})
	for e in td:
		evs.append({"kind": "t", "id": entries.t_num(e), "event": "done", "date": views._field_date(e, "Status"), "text": entries.q_field(e, "Result"), "imported": True})
	# an entry the add/state events cannot rebuild byte for byte (sub-bullet lines, trailing blank lines) keeps its text verbatim in the add event
	orig = {("q", replay.q_num(e)): (e, e in qa) for e in qo + qa}
	orig.update({("t", entries.t_num(e)): (e, e in td) for e in to + td})
	for key, (e, is_closed) in orig.items():
		mine = [x for x in evs if (x["kind"], x["id"]) == key]
		o, c = replay.ledger_replay(key[0], mine)
		if (o + c + [""])[0] != e:
			mine[0]["raw"] = e
			if is_closed:
				mine[0]["raw_closed"] = True
	return evs
