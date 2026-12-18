"""Render the handover sections backed by the ledger and live process registry."""
import os
from pathlib import Path
import re
import stat
import sys
from smk.base.errors import KitError

HEADINGS = {"Running": "Running", "Waiting": "Waiting",
            "Waiting for the user": "Waiting", "Next": "Next"}
SECTION_LIMIT = 6
LINE_LIMIT = 140


def _line(text):
	"""Keep an entry on one line and leave room for the surrounding handover."""
	text = " ".join(text.split())
	return text if len(text) <= LINE_LIMIT else text[:LINE_LIMIT - 1] + "…"


def sections():
	"""Return current work, outstanding decisions and the remaining queue."""
	L = M._submod("ledger")
	def tag(key):
		"""Disambiguate rows from registered projects in the shared handover."""
		return f"[{key}] " if M.PROJECTS else ""

	master_turns = {}
	if L.ledger_mode():
		events = L.ledger_events()
		tasks = L.ledger_replay("t", events)[0]
		questions = L.ledger_replay("q", events)[0]
		master_turns = {n: t for n, t in L.question_threads(events).items() if t["turn"] == "master"}
	else:
		tasks, questions = L.t_load()[1], L.q_load()[1]
	running, waiting, next_up, assigned = [], [], [], set()
	for row in M.read_procs():
		if row.get("kind") == "agent":
			if not M.active_agent(row):
				continue
			ids = row.get("tasks") or M.infer_tasks(row["agent"], row.get("what") or "")[0]
			assigned.update(ids)
			prefix = (" / ".join(f"T{n}" for n in ids) + " · ") if ids else ""
			name = prefix + row["agent"]
		elif M.proc_alive(row):
			name = f"PID {row['pid']}"
		else:
			continue
		details = [name, row.get("owner"), row.get("status"), row.get("what")]
		running.append(tag(row.get("project_id", "home")) + " · ".join(filter(None, details)))
	waiting.extend(tag(L.entry_project(q)) + f"Q{L.q_num(q)} {L.q_title(q)}" for q in questions)
	next_up.extend(tag(t.get("project_id", "home")) + f"Q{n} {t['title']} (reply)" for n, t in sorted(master_turns.items()))
	progress = L.progress_states(include_terminal=True)
	providers = {}
	for task in tasks:
		n = L.t_num(task)
		title = tag(L.entry_project(task)) + f"T{n} {L.q_title(task)}"
		status = re.sub(r" \(\d{4}-\d\d-\d\d\)$", "", L.q_field(task, "Status"))
		if L.is_held(task):
			waiting.append(f"{title} ({status})")
		elif n in assigned:
			continue
		elif progress.get(n) in ("review", "blocked") or status.lower().startswith(("review", "blocked")):
			waiting.append(f"{title} ({progress.get(n) or status})")
		elif progress.get(n) == "in_progress" or status.lower().startswith(("doing", "running", "in progress", "in_progress")):
			running.append(title)
		elif progress.get(n) in ("done", "failed"):
			next_up.append(f"{title} (record or review result)")
		else:
			bound = L.q_field(task, "Only provider")
			kind = L.ledger_category(L.q_field(task, "Ledger"))
			if bound and (bound, kind) not in providers:
				providers[(bound, kind)] = L.task_block_reason(bound, n, kind)
			if providers.get((bound, kind)):
				waiting.append(f"{title} ({providers[(bound, kind)]})")
			else:
				next_up.append(title)
	return {"Running": running, "Waiting": waiting, "Next": next_up}


def render(original, values):
	"""Replace the three level-two sections while keeping other sections and line endings."""
	newline = "\r\n" if "\r\n" in original else "\n"
	lines = original.splitlines(keepends=True)
	headings, fence = [], ""
	for i, line in enumerate(lines):
		marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
		if fence:
			if marker and marker[1].startswith(fence) and not marker[2].strip():
				fence = ""
			continue
		if marker:
			fence = marker[1]
			continue
		heading = re.match(r"^ {0,3}(#{1,2})[ \t]+(.+?)\s*$", line)
		if heading:
			label = re.sub(r"\s+#+$", "", heading[2])
			headings.append((i, HEADINGS.get(label) if heading[1] == "##" else None))
	if fence:
		raise ValueError("Close the fenced block in the handover before refreshing.")

	def section(name):
		"""Format the retained entries and show how many more are in the source."""
		items = values[name]
		body = ["- " + _line(item) for item in items[:SECTION_LIMIT]] or ["- None."]
		if len(items) > SECTION_LIMIT:
			body.append(f"- {len(items) - SECTION_LIMIT} more. See `procs`, `q-list` and `t-list`.")
		return newline.join([f"## {name}", "", *body, "", ""])

	seen = set()
	for (start, name), (end, _) in reversed(list(zip(headings, headings[1:] + [(len(lines), None)]))):
		if name:
			if name in seen:
				raise ValueError(f"Duplicate handover section: {name}.")
			seen.add(name)
			lines[start:end] = [section(name)]
	out = "".join(lines)
	for name in values:
		if name not in seen:
			out = out.rstrip("\r\n") + newline * 2 + section(name)
	return out


def _require_master(me):
	"""Require the live, named owner with the current fence."""
	lock = M.read_lock()
	if M.lock_unreadable(lock) or not (lock or {}).get("name") or M.owner_state(lock) != "alive":
		raise PermissionError("Claim the master role before refreshing the handover.")
	other = M._owner_mismatch(lock, me)
	if other:
		raise PermissionError(f"Handover refresh is master-only. Master is {other}.")


def cli(args):
	"""Preview the document or update it atomically while holding the master guard."""
	if args not in ([], ["--preview"]):
		raise KitError("usage: master.py handover-refresh [--preview]")
	path = Path(M.REPO) / M.HANDOVER

	def read():
		"""Read the handover without newline conversion, or return a starter."""
		try:
			return path.read_bytes().decode("utf-8")
		except FileNotFoundError:
			return "# Handover\n"

	try:
		if args:
			sys.stdout.write(render(read(), sections()))
			return
		me = M.session_pid()
		_require_master(me)
		values = sections()
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			_require_master(me)
			before = read()
			after = render(before, values)
			if before != after:
				mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
				M._submod("installer")._atomic_write(str(path), after, mode=mode)
		print(f"{M.HANDOVER}: " + ("refreshed" if after != before else "already current"))
		M.handover_size_line()
	except (OSError, ValueError) as ex:
		raise KitError(str(ex))
