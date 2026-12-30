"""Agent completion: run statistics, finish and agent-done."""
import os
import re
import subprocess
import sys
import time
import types

from smk.base.binding import for_master
from smk.ledger import access
from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import hints
from smk.agents import registry
from smk.session import processes
from smk.agents import status_files
from smk.session import file_locks
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import running
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def run_stats(args, quiet=False):
	"""Run session-stats.py (same folder) with ARGS; returns its stdout. Best effort: never raises, never fails the caller.
	Not quiet: prints the output (prefixed lines `stats: ...`)."""
	try:
		path = os.path.join(home.KIT_DIR, "session-stats.py")
		r = subprocess.run([sys.executable, "-I", path] + list(args), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90,
		                   env=P.child_env(home.PROJECT, home.STATE))
		out = r.stdout.decode("utf-8", "replace")
	except Exception:
		return ""
	if not quiet and out.strip():
		print(out.rstrip())
	return out


def _current_run(name, entries):
	"""Check that a job or agent ID still belongs to the completed run."""
	current = [e for e in running.read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))]
	if not entries:
		return not current
	return len(current) == 1 and any(e.get("agent") == current[0].get("agent") and
		(e.get("run_id") == current[0].get("run_id") if e.get("run_id") else e == current[0]) for e in entries)


def _agent_done_unlock_files(name, entries):
	"""Check registration under the claim lease so a new holder cannot claim between check and release.
	A live external worker keeps its claims: a later call releases them."""
	def release():
		"""Release only the finishing run's claims."""
		attached = any(e.get("external") and e.get("worker_pid") and not e.get("worker_exit")
		               and processes.identity_state(e["worker_pid"], e.get("worker_lstart")) != "dead" for e in entries)
		if _current_run(name, entries) and not attached:
			file_locks.unlock_files(name, quiet=True)
	try:
		file_locks._with_file_locks_lease(release)
	except Exception:
		pass


def finish_agent(job, reason, line=None, *, decorated=False, expected=None, force=False, account=None, absent=False, result=None, **event):
	"""The one end of the agent JOB (name or agent id) for every path; calling it again is harmless. Return the entries it ended
	(or the matching entry for a handoff).

	REASON and what it records in the registry entry:
	  "agent-done"   done + ended (an existing end time stays)
	  "status file"  the same + done_by / final; only when the latest STATUS is final and the entry is not done
	  "archived"     nothing more (the caller has set the `archived` stamp)
	  "orphaned"     ended + orphaned, only when the session is gone; the work is not finished, so no event and no marker
	  "handoff"      account for the matching run without closing it or sending a completion event
	ACCOUNT may record the run's tokens under the registry guard after EXPECTED is verified and return updated event fields.
	Then the file claims under the job name and the agent id are released, LINE (text or callable) is printed and the `agent_done` plugin event (fields
	EVENT) is sent once per agent: the marker `finished` (time of the event) prevents a second one. Only the first known token count
	after an event without one is sent too, with `update` true. An entry that was done before it had a marker gets the event from
	`agent-done` only. Work folders are not touched here: callers that may delete them do it afterwards."""
	now = timefmt.format_local()
	names, ended, send, update = {job}, [], reason == "agent-done", False
	os.makedirs(os.path.dirname(master_lock.GUARD), exist_ok=True)
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = running.read_procs()
		mine = [e for e in procs if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
		if absent and mine:	# registered since the caller looked: another run
			raise KitError("agent-done: run changed during completion")
		if expected is not None and mine != [expected]:
			return []
		if account is not None:
			event.update(account())
		if reason == "handoff":
			return mine
		if mine:
			send = False
		for e in mine:
			final = status_files.status_final(e, True) if reason in ("status file", "agent-done") else None
			if reason == "status file" and (e.get("done") or e.get("archived") or not final or registry.foreground_launcher_alive(e)
			                                or registry.agent_state(e, final) in registry.execution.RESERVED):
				continue
			if reason == "orphaned" and (e.get("ended") or registry.agent_state(e) != "ORPHANED"):
				continue
			if reason == "archived" and not e.get("archived"):
				continue
			if reason != "orphaned":
				if not e.get("finished"):
					if reason == "agent-done" or not e.get("done"):
						send, e["finished"] = True, now
				elif event.get("tokens") is not None and not e.get("finished_tokens"):
					send = update = True
				if send and event.get("tokens") is not None:
					e["finished_tokens"] = True
			if reason in ("agent-done", "status file"):
				if final:
					e.setdefault("done_by", reason)	# keep the original completion reason when adding tokens later
					e.update(final=final, outcome=registry.agent_state(e, final))
					if e.get("status_root"):
						try:
							status_files.collect_status(e["agent"], e["status_root"], e["status"], key=status_files.entry_key(e), force=force)
						except (OSError, KitError) as ex:
							print(f"WARNING: {job} status left in the copy: {ex}", file=sys.stderr)
				e["done"] = True
				if result:
					e["result"] = result
				from smk.usage import agent_metadata
				provider, model_id, kind = for_master(agent_metadata, _submod).Sources().resolve(
					{key: event.get(key) for key in ("provider", "model_id", "model", "kind", "tasks", "tokens")}, e)
				for key, value in (("provider", provider), ("model_id", model_id), ("job_kind", kind)):
					if value:
						e[key] = value
				if e.pop("orphaned", None):
					e.pop("ended", None)	# an orphaned agent that resumed and finished: the end is now, not the time it was orphaned
					e.pop("announced", None)
			if reason != "archived" and not e.get("ended"):
				e["ended"] = now
			if reason == "orphaned":
				e["orphaned"] = True
			names.update((e.get("agent"), e.get("agent_id")))
			ended.append(e)
		if ended:
			running.write_procs(procs)
	if ended or not mine:
		for n in names - {None, ""}:
			_agent_done_unlock_files(n, ended)
	if line:
		print(line() if callable(line) else line)
	if send and _current_run(job, ended):
		tasks = event.pop("tasks", None)
		payload = dict(dict(agent=job, tokens=None, model=None, kind=None, ledger_path=registry.LEDGER, reason=reason), **event)
		if ended and ended[0].get("run_id"):
			payload["run_id"] = ended[0]["run_id"]
		tasks = tasks or next((list(e["tasks"]) for e in reversed(ended) if e.get("tasks")), None)
		if tasks:
			payload["tasks"] = tasks	# 10.2.0, only when linked
		if update:
			payload["update"] = True
		signals.emit("agent_done", **payload)
	return ended


def _done_parse(a):
	"""Check the options and read the numbers (tasks, tokens, seconds)."""
	duration_ms, result, rework, seconds, task, tokens = a.duration_ms, a.result, a.rework, a.seconds, a.task, a.tokens
	if result is not None and result not in ("good", "fixed", "partial", "bad"):
		raise KitError("--result must be good, fixed, partial or bad")
	if rework is not None and not re.fullmatch(r"[0-9]+", str(rework)):
		raise KitError("--rework must be a nonnegative integer")
	tasks = access.current(_submod).parse_tasks(task) if task else []
	if tokens is not None:
		tokens = access.current(_submod).parse_count(tokens)
	if seconds is not None:
		seconds = access.current(_submod).parse_seconds(seconds)
	elif duration_ms is not None:
		seconds = int(round(access.current(_submod).parse_count(duration_ms) / 1000.0))
	a.seconds, a.tasks, a.tokens = seconds, tasks, tokens


def _done_registry(a):
	"""Find the registry entries of the agent: its tasks, a hand-off to a successor and the running time."""
	name, result, seconds, tasks = a.name, a.result, a.seconds, a.tasks
	reg = []
	try:
		reg = [e for e in running.read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))]
	except Exception:
		pass
	if a.run_id is not None and (not a.run_id or len(reg) != 1 or reg[0].get("run_id") != a.run_id):
		raise KitError("agent-done: stale or ambiguous run")
	if len(reg) == 1:
		a.run_id = reg[0].get("run_id")
	if not tasks:
		tasks = next((list(e["tasks"]) for e in reversed(reg) if e.get("tasks")), [])
	handoff = next((e for e in reversed(reg) if not e.get("archived") and registry.agent_state(e) == "HANDOFF"), None)	# a successor continues its job
	if handoff:
		_link_successor(handoff, a.note)
	# A hand-over is no verdict: neither a hand-off nor the closing note "continued by ..." judges the run.
	automatic = result == "partial" and str(a.note or "").startswith("continued by ")
	if automatic:
		result = None
	a.handover = None
	if result is None and (handoff or automatic):
		successors = status_files.successors(handoff, running.read_procs()) if handoff else []
		if successors and a.note is None:
			a.note = "continued by %s" % successors[-1].get("agent")
		a.handover = "continued" if successors or automatic else "handed off"
	stopped = status_files._status_mtime(handoff) if handoff else None
	if seconds is None:
		ent = next((e for e in reversed(reg) if e.get("added") and (not e.get("ended") or e.get("done_by") == "status file" or e.get("orphaned"))), None)
		t0 = timefmt.parse_local(ent["added"]) if ent is not None else None
		closed = None if ent is None or ent.get("orphaned") else ent.get("ended")
		stop = timefmt.parse_local(closed) if closed else None
		if t0 is not None and not (closed and (stop is None or stop < t0)):	# an unreadable or earlier end time leaves the time unknown
			seconds = max(int((stop or stopped or time.time()) - t0), 0)	# an agent already closed through its status file ran from registration to that close
	a.handoff, a.reg, a.result, a.seconds, a.stopped, a.tasks = handoff, reg, result, seconds, stopped, tasks


def _link_successor(entry, note):
	"""A closing note `continued by JOB` that names a registered agent of the same project records it as the successor of ENTRY."""
	named = re.match(r"continued by ([\w.-]*\w)", str(note or ""))
	if not named or not entry.get("status"):
		return
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = running.read_procs()
		found = [e for e in procs if e.get("kind") == "agent" and e.get("agent") == named[1] and e.get("agent") != entry.get("agent")
		         and status_files.entry_key(e) == status_files.entry_key(entry)]
		if found and found[-1] not in status_files.successors(entry, procs):
			found[-1]["continues"] = [*(found[-1].get("continues") or []), entry["status"]]
			running.write_procs(procs)


def _done_tokens(a):
	"""Take missing tokens from the stats ledger or an earlier ledger row and resolve provider, model and kind."""
	kind, model, name, reg, tasks, tokens = a.kind, a.model, a.name, a.reg, a.tasks, a.tokens
	from_stats = False
	stats_key = None
	if tokens is None and a.stats and not any(e.get("external") for e in reg):	# session stats cannot identify an external run
		try:
			ids = [e["agent_id"] for e in reg if e.get("agent_id")]
			run_stats(["record"], quiet=True)
			job = re.match(r"t\d+", name.lower())	# stats rows are named by task ("agent:T136 ..."), the job by "t136-..."
			for key in ids + [name] + ([job.group(0)] if job else []):
				out = run_stats(["agent-tokens", str(key)], quiet=True).split()
				if len(out) >= 1 and out[0].isdigit():
					tokens, model, from_stats = int(out[0]), model or (out[1] if len(out) > 1 else None), True
					stats_key = key
					break
		except Exception:
			pass
	dedupe = not reg or any(e.get("finished_tokens") for e in reg)	# the tokens of this run are already in the ledger
	if tokens is None and tasks:	# a late link of a finished agent: its ledger row gets the tasks, its tokens go to them
		old = registry.token_ledger_append(reg[-1].get("agent", name) if reg else name, None, dedupe=dedupe, run_id=a.run_id)
		if old and "tokens" in old:
			tokens, model, from_stats = int(old.get("tokens", 0)), model or old.get("model"), False
	entry = reg[-1] if reg else {}
	from smk.usage import agent_metadata
	metadata = for_master(agent_metadata, _submod)
	provider, model_id, kind = metadata.Sources().resolve(
		dict(agent=name, model=model, kind=kind, tasks=tasks, tokens=tokens, agent_id=stats_key), entry)
	model = metadata.known(model, model_id, entry.get("brief_model")) or None
	a.dedupe, a.entry, a.from_stats, a.kind, a.model, a.model_id, a.provider, a.stats_key, a.tokens = dedupe, entry, from_stats, kind, model, model_id, provider, stats_key, tokens


def _done_record(a, *, guarded=False):
	"""Write the row of this agent into the token ledger and return the resulting event fields."""
	dedupe, entry, from_stats, kind, model, model_id, name, note, provider, result, rework, seconds, stats_key, tasks, tokens = a.dedupe, a.entry, a.from_stats, a.kind, a.model, a.model_id, a.name, a.note, a.provider, a.result, a.rework, a.seconds, a.stats_key, a.tasks, a.tokens
	a.saved = {}
	size = {k: int(access.current(_submod).parse_count(v)) for k, v in (("files", a.files), ("plus", a.plus),
	        ("minus", a.minus), ("assets", a.assets)) if v is not None}
	record = any(v is not None for v in (tokens, seconds, model, result, note, rework, a.handover)) or size or tasks or a.run_id
	if record:
		row = {"project_id": entry.get("project_id") or registry.project_for_tasks(tasks),
		       "time": timefmt.format_local(offset=True), "agent": name, "provider": provider or "?",
		       "model": model or "?", "kind": kind or "?"}
		effort = entry.get("launch_effort", entry.get("brief_effort"))
		if effort:
			row["effort"] = effort
		if entry.get("run_id"):
			row["run_id"] = entry["run_id"]
		if tokens is not None:
			row["tokens"] = int(tokens)
		if result:
			row["result"] = result
		if result == "partial":
			row["verdict"] = "given"
		if a.handover:
			row["handover"] = a.handover
		if rework is not None:
			row["rework"] = int(rework)
		if note is not None:
			row["note"] = note
		if tasks:
			row["tasks"] = tasks	# 10.2.0: linked rows; rows without "tasks" are the unlinked agents of ledger-stats / tokens
		if seconds is not None:
			row["seconds"] = seconds	# 10.2.0
		if model_id and model_id != model:
			row["model_id"] = model_id	# 10.2.0
		public_name = entry.get("agent", name)
		finished = dict(entry, done=not a.handoff, tasks=tasks) if entry and not a.handoff else None
		old = registry.token_ledger_append(public_name, row, tasks, dedupe, run_id=a.run_id, guarded=guarded, charge=True,
		                                   entry=finished, entries=running.read_procs(), saved=a.saved, size=size)
		if old and old.get("tasks") and old["tasks"] != tasks:
			if tasks:
				print(f"NOTE: retaining the recorded task links for run {a.run_id}")
			tasks[:] = old["tasks"]
		if old and "tokens" in old:	# a repeated agent-done: the ledger row stays single, a late --task links the existing row
			print(f"NOTE: the token ledger already holds {int(old.get('tokens', 0)):,} tokens of agent {name}: not added again"
			      + (f"; linked to {','.join('T%d' % n for n in tasks)}" if tasks and not old.get("tasks") else ""))
			tokens, model, kind = int(old.get("tokens", 0)), model or old.get("model"), kind or old.get("agent_kind")
		elif a.saved.get("duplicate_tasks"):
			charged = ",".join("T%d" % n for n in a.saved["duplicate_tasks"])
			print(f"NOTE: {charged} already charged for agent {name}: {tokens} tokens not added again")
	a.kind, a.model, a.tokens = kind, model, tokens
	return dict(tokens=int(tokens) if tokens is not None else None, model=model, kind=kind or None)


def _done_close(a):
	"""Print the result, close the agent in the registry and record tokens and change size on the linked tasks."""
	assets, files, from_stats, handoff, kind, minus, model, model_id, name, plus, provider, reg, seconds, stopped, tasks, tokens = a.assets, a.files, a.from_stats, a.handoff, a.kind, a.minus, a.model, a.model_id, a.name, a.plus, a.provider, a.reg, a.seconds, a.stopped, a.tasks, a.tokens
	if not reg:
		print(f"WARNING: agent {name} is not in the registry (nothing to close; check the name)", file=sys.stderr)
	def line():
		"""Render the completion after accounting, including any deduplicated token count."""
		return f"agent {name} {'handed off, its job stays open' if handoff else 'marked done'}" + (f" ({int(a.tokens):,} tokens{' from the stats ledger' if from_stats else ''}, {a.model or '?'}, {a.kind or '?'})" if a.tokens is not None else "")

	account = (lambda: _done_record(a, guarded=True)) if a.run_id or not reg else None
	ledger_name = name
	if handoff:	# not done: no end in the registry, no event; its own name in the tasks ledger, so the successor's tokens count too
		if a.run_id and not finish_agent(name, "handoff", expected=reg[0], account=account):
			raise KitError("agent-done: run changed during completion")
		ledger_name = "%s handoff %s" % (handoff["agent"], handoff.get("agent_id") or time.strftime("%m%d-%H%M%S", time.localtime(stopped)))
		print(line() + status_files.handoff_hint(handoff))
	else:
		ended = finish_agent(name, "agent-done", line, expected=reg[0] if a.run_id else None, tokens=int(tokens) if tokens is not None else None, model=model, kind=kind or None,
		             provider=provider or None, model_id=model_id or None, tasks=tasks, force=a.force, account=account, absent=not reg, result=a.result)
		if a.run_id and not ended:
			raise KitError("agent-done: run changed during completion")
		a.reg = ended
	tokens, model, kind = a.tokens, a.model, a.kind
	if tasks:
		if tokens is None:
			print("tasks %s: no token count known (no --tokens, nothing in the stats ledger). Add it with `master.py t-tokens %s TOKENS --agent %s`"
			      % (",".join("T%d" % n for n in tasks), ",".join(str(n) for n in tasks), name))
		if a.saved.get("tokens"):
			from smk.ledger import field_cmds
			charges = a.saved["tokens"]
			field_cmds.tokens_saved(charges, a.saved["events"], ledger_name, model, model_id, kind, None, charges[0].get("run_id"))
		if a.saved.get("size"):
			access.current(_submod)._item_event_saved(a.saved["size"])


def _done_next(a):
	"""Save the start versions of the job's patches and join its patch to the next version (before the work folder goes)."""
	name, entry = a.name, next((e for e in reversed(a.reg) if e.get("work_dir")), None)
	if entry is None:
		return
	try:
		t0 = timefmt.parse_local(entry["added"]) if entry.get("added") else None
		for line in signals.agent_next(entry.get("agent") or name, entry.get("project_id") or "home", entry["work_dir"],
		                                       t0 - 1 if t0 is not None else None, refused=_not_delivered(a, entry)):
			print(line)
	except Exception as ex:	# the next version is a help only: the agent is done whatever happens here
		print("WARNING: next version: %s" % ex, file=sys.stderr)


def _not_delivered(a, entry):
	"""Why the work of this job is not joined to the next version, or None: it was closed as not delivered."""
	result = a.result or entry.get("result")	# closed again without a verdict: the one given before stands
	if result in ("bad", "partial"):
		return "closed with --result %s; `master.py next add PATCH` joins it after your own check" % result
	if entry.get("status"):
		state = re.match(r"STATUS: (FAILED|BLOCKED)\b",
		                 PC.latest_agent_status(status_files.status_abspath(entry), decorated=True) or "")
		if state:
			return "its status says %s" % state.group(1)
	return None


def _done_finish(a):
	"""Last steps: index use, next version, stats brief, build hint."""
	handoff, name, reg = a.handoff, a.name, a.reg
	if not _current_run(name, reg):
		return
	from smk.search import index_use
	for_master(index_use, _submod).done(name, reg)
	if not handoff:
		_done_next(a)
	if a.stats and os.environ.get("MASTER_NO_STATS") != "1":
		try:
			run_stats(["brief"])
		except Exception:
			pass
	try:
		for key in dict.fromkeys(e.get("project_id") or "home" for e in reg) or [home.asked_project() or "home"]:	# not registered: project of the command
			hints.build_hint(key)	# 9.6.0: last code agent done + build stale -> "compile now"
	except Exception:
		pass


READ_LINE = "Hard rules read:"	# a brief that holds it asks for this as the first line of the status file
REPORT_FIELDS = (("JUDGEMENT CALLS", "JUDGEMENT CALLS"), ("QUESTIONS: none", "QUESTIONS"))	# (the brief asks with, the report holds)
_NEXT_HEADING = re.compile(r"[ \t*_>-]*(?:JUDGEMENT CALLS|QUESTIONS|STATUS:|GATE:|#|(?:DONE|CHECKS|RULES|COST)\b[^:\n]{0,40}:)")


_REPORT_NAMED = re.compile(r"(?i)(?:\breport\b[^.\n]{0,80}?\b(?:in|into|to)|(?<!not )(?<!never )\b(?:write|create|save)(?:\s+(?:a|the|your))?)"
                           r"\s+`?((?:[\w.~-]*/)*report[\w-]*\.md)\b")


def _words(path):
	return path.strip("`'\"*_ ,;:)").rstrip(".").removeprefix("./")


def _read_line_fault(brief, status, shown):
	"""What the top of the STATUS text (its first five lines with text; the first one when the BRIEF says "first line") lacks of the
	line the BRIEF asks for, or None. SHOWN: the status file as named."""
	named = re.search(READ_LINE + r"[ \t]*(\S+?\.md)\b", brief)
	line = "%s %s" % (READ_LINE, named[1].strip("`'\"") if named else "...")
	if not status:
		return "no status file %s" % shown
	only_first = re.search(r"(?i)\bfirst line\b[^\n]{0,20}" + READ_LINE, brief)
	top = [t.lstrip("-*#> _`\t") for t in status.splitlines() if t.strip()][:1 if only_first else 5]
	said = next((t[len(READ_LINE):].lstrip("*_` \t").split() for t in top if t.startswith(READ_LINE)), [])
	if not said or named and _words(said[0]) != _words(named[1]):
		return ("the first line of %s is not `%s`" if only_first else "no line at the top of %s: `%s`") % (shown, line)
	return None


def _heading_text(text, field):
	"""None without a line that opens FIELD in TEXT, else whether text stands there: behind it or below it, before the next heading."""
	found = None
	for match in re.finditer(r"(?m)^\W*%s\b(.*)$" % field, text):
		found = bool(match[1].strip(" \t:*_`-"))
		if not found:
			below = next((t for t in text[match.end():].splitlines() if t.strip()), "")
			found = bool(below) and not _NEXT_HEADING.match(below)
		if found:
			break
	return found


def _read_text(path):
	"""The text of the file PATH, "" without one."""
	try:
		with open(path, encoding="utf-8", errors="replace") as stream:
			return stream.read(1 << 20)
	except (OSError, TypeError):
		return ""


def _done_evidence(a):
	"""Refuse to close a job that finished (its status file says so, or its final report was kept) without what its brief asks for: the hard rules line at the top of the status file and, where the
	final report was kept (named in the brief, otherwise report.md of the work folder), its fields. Not for a handoff, a FAILED job, --result bad or partial, --force."""
	entry = a.reg[-1] if a.reg else {}
	if a.handoff or a.force or a.result in ("bad", "partial") or not entry.get("status"):
		return
	path = status_files.status_abspath(entry)
	if re.match(r"STATUS: (FAILED|HANDOFF|BLOCKED)\b", PC.latest_agent_status(path, decorated=True) or ""):
		return
	work = entry.get("work_dir") or ""
	briefs = [entry.get("brief_path"), status_files.find_brief(entry.get("agent") or a.name, status_files.entry_key(entry)),
	          work and os.path.join(work, "brief.md")]
	brief = next((text for text in (_read_text(p) for p in briefs if p) if text), "")
	# A launcher may have created an empty report.md beside the report the brief actually requests.
	named = dict.fromkeys(_REPORT_NAMED.findall(brief))
	reports, missing = [], []
	for name in named:
		places = [os.path.join(top, name) for top in (work, home.REPO) if top] + [os.path.expanduser(name)]
		kept = next((p for p in places if os.path.isfile(p)), None)
		if kept:
			reports.append(_read_text(kept))
		else:
			missing.append("no report file %s" % name)
	default = os.path.join(work, "report.md") if work else ""
	if not named and os.path.isfile(default):
		reports.append(_read_text(default))
	# A saved default report still signals completion even if the requested file is missing.
	if not any(reports) and not status_files.status_final(path, decorated=True) and not (named and _read_text(default)):
		return
	status = _read_text(path)
	if READ_LINE in brief:
		fault = _read_line_fault(brief, status, entry["status"])
		if fault:
			missing.append(fault)
	if reports:
		for asked, field in REPORT_FIELDS:
			if asked not in brief:
				continue
			found = [_heading_text(text, field) for text in (*reports, status)]	# apart: the next file is no text below a heading
			said = None if all(value is None for value in found) else True in found
			if not said:
				missing.append("no %s in the report or the status file" % field if said is None else "no text below %s" % field)
	if missing:
		raise KitError("agent-done %s: the brief asks for what is missing: %s. Let the agent add it, or check its work yourself and close with "
		               "--force; for a job that did not deliver, --result bad or partial." % (a.name, "; ".join(missing)))


def _done_patch(a):
	"""Refuse to close a job whose patch hand-over is not in order (before its work folder goes). Skipped like the evidence check."""
	entry = a.reg[-1] if a.reg else {}
	if a.handoff or a.force or a.result in ("bad", "partial") or not entry.get("work_dir"):
		return
	if entry.get("status") and re.match(r"STATUS: (FAILED|HANDOFF|BLOCKED)\b",
	                                    PC.latest_agent_status(status_files.status_abspath(entry), decorated=True) or ""):
		return
	why = signals.patch_problem(entry.get("agent") or a.name, entry["work_dir"])
	if why:
		raise KitError("agent-done %s: patch refused: %s. Then repeat agent-done; after your own check --force closes it, "
		               "--result bad or partial for a job that did not deliver." % (a.name, why))


def agent_done(name, tokens=None, model=None, kind=None, task=None, seconds=None, duration_ms=None, files=None, plus=None, minus=None, assets=None, result=None, rework=None, note=None, *, stats=True, run_id=None, force=False):
	"""task (10.2.0): "N[,N]" task numbers; explicit wins, else the tasks of the registry entry (agent-add/brief --task). With known
	tokens or time, every linked task gets a "tokens" event in the tasks ledger (task_tokens_add). Time (10.2.0): --seconds /
	--duration-ms, else registration -> now of the registry entry. Model (10.2.0): the exact id is resolved when only an alias is given."""
	a = types.SimpleNamespace(stats=stats, run_id=run_id, name=name, tokens=tokens, model=model, kind=kind, task=task, seconds=seconds, duration_ms=duration_ms, files=files, plus=plus, minus=minus, assets=assets, result=result, rework=rework, note=note)
	a.force = force
	_done_parse(a)
	_done_registry(a)
	_done_evidence(a)
	_done_patch(a)
	_done_tokens(a)
	if not a.run_id and a.reg:	# an unregistered name is recorded under the guard, after the registry is checked
		_done_record(a)
	_done_close(a)
	_done_finish(a)
