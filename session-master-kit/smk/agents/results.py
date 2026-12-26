"""Agent completion: run statistics, finish and agent-done."""
import os
import re
import subprocess
import sys
import time
import types

from smk.base.errors import KitError
from smk.base import timefmt
from smk.agents import hints
from smk.agents import registry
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
	"""Check registration under the claim lease so a new holder cannot claim between check and release."""
	def release():
		"""Release only the finishing run's claims."""
		if _current_run(name, entries):
			file_locks.unlock_files(name, quiet=True)
	try:
		file_locks._with_file_locks_lease(release)
	except Exception:
		pass


def finish_agent(job, reason, line=None, *, decorated=False, expected=None, force=False, account=None, **event):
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
	with open(master_lock.GUARD, "a+") as g:
		locking.lock_ex(g)
		procs = running.read_procs()
		mine = [e for e in procs if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))]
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
				provider, model_id, kind = _submod("agent_metadata").Sources().resolve(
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
	tasks = _submod("ledger").parse_tasks(task) if task else []
	if tokens is not None:
		tokens = _submod("ledger").parse_count(tokens)
	if seconds is not None:
		seconds = _submod("ledger").parse_seconds(seconds)
	elif duration_ms is not None:
		seconds = int(round(_submod("ledger").parse_count(duration_ms) / 1000.0))
	a.seconds, a.tasks, a.tokens = seconds, tasks, tokens


def _done_registry(a):
	"""Find the registry entries of the agent: its tasks, a hand-off to a successor and the running time."""
	name, result, seconds, tasks = a.name, a.result, a.seconds, a.tasks
	reg = []
	try:
		reg = [e for e in running.read_procs() if e.get("kind") == "agent" and name in (e.get("agent"), e.get("agent_id"))]
	except Exception:
		pass
	if a.run_id is not None and (not a.run_id or len(reg) != 1 or reg[0].get("run_id") != a.run_id or not reg[0].get("external")):
		raise KitError("agent-done: stale or ambiguous external run")
	if len(reg) == 1:
		a.run_id = reg[0].get("run_id")
	if not tasks:
		tasks = next((list(e["tasks"]) for e in reversed(reg) if e.get("tasks")), [])
	handoff = next((e for e in reversed(reg) if not e.get("archived") and registry.agent_state(e) == "HANDOFF"), None)	# a successor continues its job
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
	metadata = _submod("agent_metadata")
	provider, model_id, kind = metadata.Sources().resolve(
		dict(agent=name, model=model, kind=kind, tasks=tasks, tokens=tokens, agent_id=stats_key), entry)
	model = metadata.known(model, model_id, entry.get("brief_model")) or None
	a.dedupe, a.entry, a.from_stats, a.kind, a.model, a.model_id, a.provider, a.stats_key, a.tokens = dedupe, entry, from_stats, kind, model, model_id, provider, stats_key, tokens


def _done_record(a, *, guarded=False):
	"""Write the row of this agent into the token ledger and return the resulting event fields."""
	dedupe, entry, from_stats, kind, model, model_id, name, note, provider, result, rework, seconds, stats_key, tasks, tokens = a.dedupe, a.entry, a.from_stats, a.kind, a.model, a.model_id, a.name, a.note, a.provider, a.result, a.rework, a.seconds, a.stats_key, a.tasks, a.tokens
	a.saved = {}
	size = {k: int(_submod("ledger").parse_count(v)) for k, v in (("files", a.files), ("plus", a.plus),
	        ("minus", a.minus), ("assets", a.assets)) if v is not None}
	record = any(v is not None for v in (tokens, seconds, model, result, note, rework, a.handover)) or size or tasks or a.run_id
	if record:
		row = {"project_id": entry.get("project_id") or registry.project_for_tasks(tasks),
		       "time": timefmt.format_local(), "agent": name, "provider": provider or "?",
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

	account = (lambda: _done_record(a, guarded=True)) if a.run_id else None
	ledger_name = name
	if handoff:	# not done: no end in the registry, no event; its own name in the tasks ledger, so the successor's tokens count too
		if a.run_id and not finish_agent(name, "handoff", expected=reg[0], account=account):
			raise KitError("agent-done: run changed during completion")
		ledger_name = "%s handoff %s" % (handoff["agent"], handoff.get("agent_id") or time.strftime("%m%d-%H%M%S", time.localtime(stopped)))
		print(line() + status_files.handoff_hint(handoff))
	else:
		ended = finish_agent(name, "agent-done", line, expected=reg[0] if a.run_id else None, tokens=int(tokens) if tokens is not None else None, model=model, kind=kind or None,
		             provider=provider or None, model_id=model_id or None, tasks=tasks, force=a.force, account=account)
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
			_submod("ledger")._item_event_saved(a.saved["size"])


def _done_finish(a):
	"""Last steps: index use, clean-up of the work folder, stats brief, build hint."""
	handoff, name, reg = a.handoff, a.name, a.reg
	if not _current_run(name, reg):
		return
	_submod("index_use").done(name, reg)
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
	if not handoff and _current_run(name, reg):
		signals.complete(name)	# removes the work folder and the copy of this agent when nothing keeps them; its decision is the last line


def agent_done(name, tokens=None, model=None, kind=None, task=None, seconds=None, duration_ms=None, files=None, plus=None, minus=None, assets=None, result=None, rework=None, note=None, *, stats=True, run_id=None, force=False):
	"""task (10.2.0): "N[,N]" task numbers; explicit wins, else the tasks of the registry entry (agent-add/brief --task). With known
	tokens or time, every linked task gets a "tokens" event in the tasks ledger (task_tokens_add). Time (10.2.0): --seconds /
	--duration-ms, else registration -> now of the registry entry. Model (10.2.0): the exact id is resolved when only an alias is given."""
	a = types.SimpleNamespace(stats=stats, run_id=run_id, name=name, tokens=tokens, model=model, kind=kind, task=task, seconds=seconds, duration_ms=duration_ms, files=files, plus=plus, minus=minus, assets=assets, result=result, rework=rework, note=note)
	a.force = force
	_done_parse(a)
	_done_registry(a)
	_done_tokens(a)
	if not a.run_id:
		_done_record(a)
	_done_close(a)
	_done_finish(a)
