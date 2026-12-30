"""Render the handover sections backed by the ledger and live process registry."""
import os
from pathlib import Path
import re
import stat
import sys
from smk.ledger import access
from smk.base.errors import KitError

M = globals().get("M")	# supplied by master._submod

HEADINGS = {"Running": "Running", "Waiting": "Waiting",
            "Waiting for the user": "Waiting", "Next": "Next"}
SECTION_LIMIT = 6
LINE_LIMIT = 140


def _line(text):
	"""Keep an entry on one line and leave room for the surrounding handover."""
	text = " ".join(text.split())
	return text if len(text) <= LINE_LIMIT else text[:LINE_LIMIT - 1] + "…"


def sections(live=None):
	"""Return current work, outstanding decisions and the remaining queue."""
	L = access.current(M._submod)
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
			if live:
				live[0].append(" ".join(filter(None, [prefix.rstrip(" ·"), row["agent"], row.get("status")])))
				continue
			name = prefix + row["agent"]
		elif not live and M.proc_alive(row):
			name = f"PID {row['pid']}"
		else:
			continue
		details = [name, row.get("owner"), row.get("status"), row.get("what")]
		running.append(tag(row.get("project_id", "home")) + " · ".join(filter(None, details)))
	waiting.extend(tag(L.entry_project(q)) + f"Q{L.q_num(q)} {L.q_title(q)}" for q in questions)
	next_up.extend(tag(t.get("project_id", "home")) + f"Q{n} {t['title']} (reply)" for n, t in sorted(master_turns.items()))
	notes = {}
	progress = L.progress_states(include_terminal=True, blocked_notes=notes)
	if live:
		live[1].extend(waiting)
	providers = {}
	for task in tasks:
		n = L.t_num(task)
		title = tag(L.entry_project(task)) + f"T{n} {L.q_title(task)}"
		status = re.sub(r" \(\d{4}-\d\d-\d\d\)$", "", L.q_field(task, "Status"))
		if live:
			if status.lower().startswith(("blocked", "paused")) or L.is_paused(task):
				live[2].append(f"T{n} {status}")
			elif progress.get(n) == "blocked":
				live[2].append(f"T{n} {notes.get(n) or 'blocked'}")
			continue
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


def live_rows():
	"""The four bounded lists and their full-list commands."""
	from smk.session import services
	agents, questions, held = [], [], []
	sections(live=(agents, questions, held))
	return [("Agents", "procs", agents), ("Questions", "q-list", questions),
	        ("Blocked or paused", "t-list", held), ("Services", "procs", services.status_lines())]


def live_block(rows, nl):
	"""Reserve space for all four lists, including markers and CRLF."""
	from smk.session.handover import BEGIN, END
	lines = [BEGIN]
	for label, command, items in rows:
		lines.append(label + (":" if items else ": none"))
		used = 0
		for i, item in enumerate(items):
			line = "- " + _line(item).replace("<!--", "&lt;!--")
			if used + len(line) + len(nl) > 350:
				lines.append(f"- and {len(items) - i} more: {command}")
				break
			lines.append(line)
			used += len(line) + len(nl)
	return nl.join(lines + [END])


def _publish(path, before, after, stamp):
	"""Swap in a complete file, retaining a racing editor's version on conflict."""
	from smk.base import platform_compat as PC

	def publish(tmp, dst):
		# A generated list update cannot certify a manual rewrite to the compaction guard.
		os.utime(tmp, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
		if path.is_symlink() or path.read_bytes() != before:
			raise OSError("handover edited during refresh")
		# A plain replace after the comparison could discard a save between the two.
		backup = PC.exchange_files(tmp, dst)
		# Keep the displaced file out of write_file's error cleanup.
		if Path(backup).read_bytes() != before:
			print(f"Concurrent handover edit saved at {backup}", file=sys.stderr)
		else:
			os.unlink(backup)

	PC.state_files().write_file(str(path), after, replace=publish, mode=stat.S_IMODE(stamp.st_mode))


def refresh(add=False, data=None, preview=False):
	"""Read under the master guard. Hooks leave a missing or malformed block alone."""
	from smk.session import locking
	from smk.session.handover import BEGIN, END, markers
	path = Path(M.REPO) / M.HANDOVER
	if not add and (not path.is_file() or BEGIN.encode() not in path.read_bytes()):
		return
	me = M.session_pid()
	with locking.master_guard(M.GUARD, preview, wait=1):
		if not preview:
			_require_master(me)
		if data and M._owner_mismatch(M.read_lock(), me, session_id=data.get("session_id")):
			return
		if path.is_symlink():
			raise ValueError("Refusing a linked handover.")
		stamp = path.stat() if path.exists() else None
		before = path.read_bytes() if stamp else b""
		text = before.decode("utf-8")
		nl = "\r\n" if "\r\n" in text else "\n"
		span = markers(text)
		if span:
			left, right = text[:span[0]], text[span[1]:]
		elif add and BEGIN not in text and END not in text:
			left = text + (nl if text and not text.endswith("\n") else "")
			right = nl
		elif add:
			raise ValueError("Expected one ordered pair of handover markers.")
		else:
			return
		after = (left + live_block(live_rows(), nl) + right).encode()
		if preview:
			sys.stdout.write(after.decode())
			return
		if before != after:
			_require_master(me)
			if stamp:
				_publish(path, before, after, stamp)
			else:
				from smk.base import platform_compat as PC
				PC.state_files().write_file(str(path), after, replace=PC.move_to_new)
		return before != after


def auto_refresh(data=None):
	"""Keep hook stdout clean and let the normal startup and guards run on failure."""
	try:
		refresh(data=data)
	except PermissionError:
		pass
	except Exception as ex:
		print(f"Handover refresh skipped: {ex}", file=sys.stderr)


def cli(args):
	"""Preview or update either the live block or the original manual sections."""
	from smk.session.handover import BEGIN, END
	if args not in ([], ["--preview"], ["--add-block"]):
		raise KitError("usage: master.py handover-refresh [--preview|--add-block]")
	path = Path(M.REPO) / M.HANDOVER

	def read():
		"""Read the handover without newline conversion, or return a starter."""
		try:
			return path.read_bytes().decode("utf-8")
		except FileNotFoundError:
			return "# Handover\n"

	try:
		text = read()
		if args == ["--add-block"] or BEGIN in text or END in text:
			refresh(add=args == ["--add-block"], preview=args == ["--preview"])
			if args != ["--preview"]:
				M.handover_size_line()
			return
		if args:
			sys.stdout.write(render(text, sections()))
			return
		me = M.session_pid()
		_require_master(me)
		values = sections()
		with open(M.GUARD, "a+") as guard:
			M.lock_ex(guard)
			_require_master(me)
			before = read()
			if BEGIN in before or END in before:
				raise ValueError("Handover changed during section refresh.")
			after = render(before, values)
			if before != after:
				mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
				M._submod("installer")._atomic_write(str(path), after, mode=mode)
		print(f"{M.HANDOVER}: " + ("refreshed" if after != before else "already current"))
		M.handover_size_line()
	except (OSError, ValueError) as ex:
		raise KitError(str(ex))
