"""Optional ledger fields (t-set, t-spend, q-cost, ...), token entries, project labels, reopen."""
import json
import os
import re
import sys
from smk.base.errors import KitError
from smk.base import timefmt
from smk.base import platform_compat as PC
from smk.ledger import host
from smk.ledger import places
from smk.ledger import store
from smk.ledger import entries
from smk.ledger import format
from smk.ledger import timing
from smk.ledger import token_sums
from smk.ledger import replay
from smk.ledger import views
from smk.ledger import archive
from smk.ledger import append
from smk.ledger import chat
from smk.ledger import history
open = PC.text_open  # text files are UTF-8 on every OS


def task_tokens_add(tasks, tokens, agent=None, model=None, agent_kind=None, note=None, strict=True, seconds=None, skip_recorded=False, run_id=None):
	"""Append "tokens" events for TASKS (tokens and seconds split evenly), regenerate the tasks view, fire t_tokens per task. tokens
	or seconds may be None (not known). strict (t-tokens): refusals raise KitError; not strict (agent-done): a warning line and nothing written.
	10.8.1: a negative TOKENS is a correction record (needs NOTE; event field "correction"). skip_recorded (agent-done): skip tokens
	already charged to the same run or a legacy record of the same agent. A matching run can still supply missing time."""
	def refuse(text):
		"""Raise KitError with TEXT in strict mode, otherwise print it as a warning."""
		if strict:
			raise KitError(text)
		print("WARNING: " + text, file=sys.stderr)
	hint = "`master.py t-tokens %s %d%s%s`" % (",".join(str(n) for n in tasks), tokens or 0, f" --seconds {seconds}" if seconds else "",
	                                           f" --agent {agent}" if agent else "")
	if not places.ledger_mode():
		return refuse(f"task tokens need the ledger: run `master.py ledger-import` once, then {hint}")
	if not strict:
		try:
			owner = host.up("master_blocks")(host.up("session_pid")())
		except Exception:
			owner = None
		if owner:
			return refuse(f"tasks ledger is written only by the master session ({owner}); the master runs {hint}")
	evs = store.ledger_events(False)
	correction = tokens is not None and tokens < 0
	if correction and not (note or "").strip():
		return refuse("a negative token count is a correction: give --note with the reason")
	if skip_recorded and tokens is not None and agent:
		dup = format.tasks_with_agent_tokens(tasks, agent, evs, run_id=run_id)
		if dup:
			print("NOTE: %s already hold a tokens record of agent %s (t-tokens/agent-done): %d tokens not added again; correct a wrong "
			      "record with `master.py t-tokens N -- -TOKENS --note REASON`" % (",".join("T%d" % n for n in dup), agent, tokens))
			if not run_id or seconds is None or correction:
				return None
			# A legacy name match alone cannot identify which run lacks a duration.
			prior = [e for e in evs if e.get("kind") == "t" and e.get("event") == "tokens"
			         and e.get("run_id") == run_id and not e.get("correction")]
			if not prior or any(e.get("seconds") is not None for e in prior):
				return None
			tokens = None
	known = {int(e["id"]) for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	bad = [n for n in tasks if n not in known]
	if bad:
		if strict:
			raise KitError("no such task: %s (see t-list --all)" % ", ".join("T%d" % n for n in bad))
		print("WARNING: no such task %s: its share is not recorded" % ", ".join("T%d" % n for n in bad), file=sys.stderr)
		tasks = [n for n in tasks if n in known]
		if not tasks:
			return None
	k = len(tasks)
	d = timefmt.format_local(fmt="%Y-%m-%d")
	share = lambda v, i: None if v is None else v // k + (v % k if i == 0 else 0)
	model_id = resolve_model_id(agent, model)
	new = []
	for i, n in enumerate(tasks):
		ev = {"kind": "t", "id": n, "event": "tokens", "date": d}
		for key, v in (("tokens", share(tokens, i)), ("seconds", share(seconds, i)), ("agent", agent), ("run_id", run_id), ("model", model),
		               ("model_id", model_id if model_id and model_id != model else None), ("agent_kind", agent_kind), ("note", note)):
			if v is not None and v != "":
				ev[key] = v
		if correction:
			ev["correction"] = True
		if k > 1:
			ev["split"] = k
			if tokens is not None:
				ev["total"] = tokens
			if seconds is not None:
				ev["total_seconds"] = seconds
		new.append(ev)
	if append.ledger_append(new) is False:
		return None
	return tokens_saved(new, evs, agent, model, model_id, agent_kind, note, run_id)


def tokens_saved(new, evs, agent, model, model_id, agent_kind, note, run_id):
	"""Refresh task totals and notify plugins after the charge has been committed."""
	k = len(new)
	views.write_view("t")
	summ = token_sums.task_token_summary(store.ledger_events(False))
	titles = {int(e["id"]): e.get("title", "") for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	for ev in new:
		n = ev["id"]
		s = summ.get(n) or {"tokens": 0, "seconds": 0, "agents": set(), "manual": 0, "models": {}}
		got = ([f"{ev['tokens']:+,} tokens"] if "tokens" in ev else []) + ([f"+{format.fmt_dur(ev['seconds'])} agent time"] if "seconds" in ev else [])
		print(f"T{n}: " + ", ".join(got or ["+0 tokens"]) + (f" (1/{k} share)" if k > 1 else "") + f"; total {timing.tokens_note(s)}")
		host.up("plugin_event")("t_tokens", id=n, title=titles.get(n, ""), tokens=ev.get("tokens"), seconds=ev.get("seconds"), total=s["tokens"],
		             total_seconds=s["seconds"], agents=len(s["agents"]), split=k, agent=agent, model=model, model_id=model_id or model,
		             kind=agent_kind, note=note, **({"run_id": run_id} if run_id else {}), **chat._qt_paths(places.t_path(), "tasks_path"))
	return [ev["id"] for ev in new]


def resolve_model_id(agent=None, model=None):
	"""Exact model id: MODEL when it already is one (contains a digit, e.g. claude-opus-5-5), else the model of AGENT's transcript in the
	stats ledger (session-stats.py agent-tokens; best effort, off with MASTER_NO_STATS=1), else None."""
	if model and re.search(r"\d", model):
		return model
	if agent and os.environ.get("MASTER_NO_STATS") != "1":
		try:
			out = host.up("run_stats")(["agent-tokens", str(agent)], quiet=True).split()
			if len(out) >= 2 and re.search(r"\d", out[1]):
				return out[1]
		except Exception:
			pass
	return None


def item_event(kind, n, event, fields, must_exist=True, require_question=None):
	"""Append one event of an existing item (master-only like every ledger write), regenerate the view. Exits when the item is unknown."""
	if not places.ledger_mode():
		raise KitError(f"{kind}-{event} needs the ledger: run `master.py ledger-import` once")
	evs = store.ledger_events(False)
	if must_exist and not any(e.get("kind") == kind and e.get("event") in (("add", "ask") if kind == "q" else ("add",)) and str(e.get("id")) == str(n) for e in evs):
		raise KitError(f"no such {'task' if kind == 't' else 'question'}: {kind.upper()}{n} (see {kind}-list --all)")
	ev = {"kind": kind, "id": n, "event": event, "date": timefmt.format_local(fmt="%Y-%m-%d")}
	ev.update({k: v for k, v in fields.items() if k in ("on", "pref_provider", "pref_model") or (v is not None and v != "" and v != [])})
	if append.ledger_append([ev], require_question=require_question) is not False:
		chat._item_event_saved(ev)
	return ev


_INT = lambda v: int(format.parse_count(v))


_USD = lambda v: round(format._num(str(v).lstrip("$"), None) if format._num(str(v).lstrip("$"), None) is not None else _bad_value(v), 4)


_YN = lambda v: v if v in ("yes", "no") else _bad_value(v)


_QIDS = lambda v: [int(x.lstrip("Qq")) for x in re.split(r"[,\s]+", v.strip()) if x.lstrip("Qq").isdigit()] or _bad_value(v)


def _bad_value(v):
	"""Report an invalid value V with status 2."""
	raise KitError(f"usage: wrong value: {v}", code=2)


def _project_scope(value):
	"""Use the registered home ID when a command scopes itself to the implicit named home."""
	return "home" if entries._named_home_owner(value) else chat._project_arg(value)


def _only_provider_arg(value):
	"""Return the provider id (lower case) of --only-provider, or "none" (clears the binding); exit 2 when it is no provider."""
	v = str(value).strip().lower()
	if v != "none" and v not in host.up("P").PROVIDERS:
		raise KitError(f"usage: unknown provider: {value} (known: {', '.join(host.up('P').PROVIDERS)}, or none to clear)", code=2)
	return v


def _task_override_provider(n):
	"""The task's preferred provider, independent of any provider restriction."""
	from smk.ledger import progress
	return progress.settings(n).get("pref_provider") or ""


def only_provider_conflict(only, override):
	"""Return the refusal text when the strict provider ONLY and the preferred provider OVERRIDE of a task name different providers, else ""."""
	if only and only != "none" and override and override != only:
		return f"the task prefers provider {override} (provider/model override) but may only run on {only}: change or clear the override first"
	return ""


def ledger_category(text):
	"""Return the category recorded in a task's Ledger field text ("...; category art; ..."), else None."""
	found = re.search(r"(?:^|; )category ([^;]+)", text or "")
	return found.group(1).strip() if found else None


def task_provider_check(n, provider, only=None):
	"""Return (True, "") when PROVIDER may run task N (not bound, or bound to PROVIDER and PROVIDER usable), else (False, text)."""
	if only is None:
		only = archive.task_only_providers().get(n) if places.ledger_mode() else None
	if not only:
		return True, ""
	if provider != only:
		return False, f"T{n} can only be run by provider {only} (not {provider or 'an unknown provider'})"
	why = archive.task_block_reason(only, n)
	return (False, f"T{n} is BLOCKED: only provider {only} may run it and {why}") if why else (True, "")


# command -> (kind, event, positional choices or None, {flag: parser}, required flags, usage tail)
LEDGER_FIELD_CMDS = {
	"t-set": ("t", "set", None, {"category": lambda v: format.check_choice(v, format.T_CATEGORIES, "--category"), "project": chat._project_arg,
	          "title": str, "text": str, "only-provider": _only_provider_arg, "after": str,
	          "importance": str, "est": str, "pref-provider": str, "pref-model": str}, (),
	          "[--category C] [--project NAME] [--title TITLE] [--text TASK] [--only-provider PROVIDER|none] [--after DEPENDENCIES|none]"),
	"t-redo": ("t", "rework", None, {"reason": lambda v: format.check_choice(v, token_sums.REWORK_REASONS, "--reason"), "note": str}, ("reason",),
	           "--reason markup|taste|bug|misread|other [--note TEXT]"),
	"t-spend": ("t", "spend", None, {"usd": _USD, "provider": str, "requests": _INT, "redos": _INT, "note": str}, ("usd",),
	            "--usd X [--provider P] [--requests R] [--redos K] [--note TEXT]"),
	"t-wait": ("t", "wait", ("start", "end"), {"reason": lambda v: format.check_choice(v, token_sums.WAIT_REASONS, "--reason"), "note": str}, (),
	           "start|end [--reason question|demo|review|other] [--note TEXT]"),
	"t-link": ("t", "link", None, {"q": _QIDS, "demo": str, "review": str}, (), "[--q N[,N]] [--demo ID] [--review PATH]"),
	"t-size": ("t", "size", None, {"files": _INT, "plus": _INT, "minus": _INT, "assets": _INT}, (),
	           "[--files F] [--plus P] [--minus M] [--assets A]"),
	"t-check": ("t", "check", None, {"run": _INT, "passed": _INT, "failed": _INT, "recheck": _YN}, (),
	            "[--run R] [--passed P] [--failed F] [--recheck yes|no]"),
	"q-cost": ("q", "cost", None, {"tokens": _INT, "usd": _USD}, (), "[--tokens T] [--usd X]"),
	"q-rule": ("q", "rule", None, {"doc": str}, ("doc",), "--doc PATH"),
}


def ledger_field_cmd(cmd, args):
	"""10.2.0: t-set / t-redo / t-spend / t-wait / t-link / t-size / t-check / q-cost / q-rule N ...: one event of item N."""
	kind, event, pos, flags, req, tail = LEDGER_FIELD_CMDS[cmd]
	usage = f"usage: master.py {cmd} N {tail}"
	args = list(args)
	if not args or not args[0].lstrip("QqTt").isdigit():
		raise KitError(usage + "\n  missing or wrong: N (a number)", code=2)
	n = int(args.pop(0).lstrip("QqTt"))
	fields = {}
	if pos:
		if not args or args[0] not in pos:
			raise KitError(usage + "\n  missing or wrong: " + "|".join(pos), code=2)
		fields["action"] = args.pop(0)
	while args:
		a = args.pop(0)
		f = a[2:] if a.startswith("--") else None
		if f not in flags or not args:
			raise KitError(usage + f"\n  missing or wrong: {a}", code=2)
		fields[f] = flags[f](args.pop(0))
		if cmd == "t-set" and f in ("title", "text"):
			# Keep task content inside its Markdown field.
			value = " ".join(fields[f].split()) if f == "title" else fields[f].strip()
			if not value or len(value) > (200 if f == "title" else 4000):
				raise KitError("Invalid task title or description")
			fields[f] = value
	miss = [f for f in req if f not in fields]
	if miss or not fields:
		raise KitError(usage + "\n  missing or wrong: " + (", ".join("--" + m for m in miss) or "at least one flag"), code=2)
	if event == "wait" and "reason" not in fields:
		fields["reason"] = "other"
	if cmd == "t-set":
		from smk.ledger import progress
		fields.update(progress.preferences(fields.pop("pref-provider", None), fields.pop("pref-model", None)))
		if "importance" in fields:
			progress.priority(fields["importance"])
		if "est" in fields:
			plugin = host.progress_plugin()
			if not callable(getattr(plugin, "ledger_changes", None)):
				raise KitError("Estimate requires ledger progress support")
			try:
				fields["_progress"] = dict(est_seconds=plugin.parse_duration(fields.pop("est")))
			except ValueError as exc:
				raise KitError(str(exc)) from exc
	if "only-provider" in fields:
		fields["only_provider"] = fields.pop("only-provider")
		conflict = only_provider_conflict(fields["only_provider"], fields["pref_provider"] if "pref_provider" in fields else _task_override_provider(n))
		if conflict:
			raise KitError(conflict)
	if "after" in fields:
		fields["on"] = _task_wait_refs(fields.pop("after"), allow_clear=True)
	item_event(kind, n, event, fields)
	print(f"{kind.upper()}{n} {event}: " + ", ".join(f"{k}={v}" for k, v in fields.items()))


def project_cmd(cmd, args):
	"""t-project / q-project (10.10.0): `N[,N...] NAME` labels the listed tasks/questions, `--unassigned NAME` labels every open
	entry that has no project label (ledger events "set" with the project)."""
	kind = cmd[0]
	usage = f"usage: master.py {cmd} N[,N...] NAME | {cmd} --unassigned NAME"
	args = list(args)
	if args[:1] == ["--unassigned"] and len(args) == 2:
		head, opn, other = views.t_load() if kind == "t" else views.q_load()
		num = entries.t_num if kind == "t" else replay.q_num
		if kind == "q":
			threads, author = history.conversations()
			opn.extend(block for n, block in author.items() if threads[n]["turn"] != "closed")
		ids = [num(e) for e in sorted(opn, key=num) if is_unassigned(e)]
		name = chat._project_arg(args[1])
	elif len(args) == 2 and re.match(r"^[TtQq]?\d+([,\s]+[TtQq]?\d+)*$", args[0]):
		ids = [int(x.lstrip("TtQq")) for x in re.split(r"[,\s]+", args[0]) if x]
		name = chat._project_arg(args[1])
	else:
		raise KitError(usage)
	ids = list(dict.fromkeys(ids))
	if ids:
		if not places.ledger_mode():
			raise KitError("Project assignment needs the ledger: run master.py ledger-import first")
		known = {ev["id"] for ev in store.ledger_events(False) if ev["kind"] == kind and ev["event"] in ("add", "ask")}
		for n in ids:
			if n not in known:
				raise KitError(f"No such item: {kind.upper()}{n}")
		date = timefmt.format_local(fmt="%Y-%m-%d")
		events = [dict(kind=kind, id=n, event="set", date=date, project=name) for n in ids]
		append.ledger_append(events)
		for ev in events:
			chat._item_event_saved(ev)
	print(f"{len(ids)} {'task' if kind == 't' else 'question'}(s) labelled {name}" + (": " + ", ".join(f"{kind.upper()}{n}" for n in ids) if ids else ""))
	return ids


def item_reopen(kind, n, reason=None, note=None, text=None, default=None, pictures=()):
	"""Reopen an item, optionally recording a new question and default or a task rework reason and note."""
	if not places.ledger_mode():
		raise KitError("reopen needs the ledger: run `master.py ledger-import` first")
	evs = store.ledger_events()
	opn, closed = replay.ledger_replay(kind, evs)
	pat = "### %s%d " % (kind.upper(), n)
	thread = replay.question_threads(evs).get(n) if kind == "q" else None
	author_chat = thread and thread["starter"] == "author" and thread["turn"] in ("answered", "closed")
	if not author_chat and not any(b.startswith(pat) for b in closed):
		raise KitError(f"{kind.upper()}{n} is not closed (nothing to reopen)")
	ev = {"kind": kind, "id": n, "event": "reopen", "date": timefmt.format_local(fmt="%Y-%m-%d")}
	if author_chat:
		ev["_revision"] = thread["revision"]
		if text is None:
			text = next(m["text"] for m in reversed(thread["messages"]) if m["side"] == "master")
	if text is not None:
		if not text.strip() or len(text) > 4000 or "\0" in text:
			raise KitError("A message needs 1 to 4000 characters.")
		ev["text"] = text
		replay._set_prompt_default(ev, default)
	if pictures and kind == "q":
		ev["pictures"] = chat._event_pictures(n, pictures)
	ev.update({k: v for k, v in (("reason", reason), ("note", note)) if v})
	append.ledger_append([ev])
	views.write_view(kind)
	if kind == "t":
		host.up("plugin_event")("ledger_event", kind=kind, id=n, type="reopen", fields=json.dumps({"note": note or ""}),
		               **chat._qt_paths(places.t_path(), "tasks_path"))
	print(f"{kind.upper()}{n} reopened")


def is_unassigned(e):
	"""Return True when the task/question entry E has no project: no `- Project:` line, or the master has still to decide it."""
	return entries.q_field(e, "Project") in ("", entries.PROJECT_UNDECIDED)


def _task_wait_refs(value, allow_clear=False):
	"""Parse ordered dependencies, keeping job names and author instructions case-sensitive."""
	if allow_clear and value.strip().lower() in ("", "none"):
		return []
	refs, bad, keys = [], [], set()
	for part in value.split(","):
		part = re.sub(r"^after ", "", " ".join(part.split()), flags=re.I)
		kind, _, arg = part.partition(" ")
		kind = kind.lower()
		if kind == "author":
			key = arg.split(" ", 1)[0]
			if key in keys or not re.fullmatch(r"[\w.-]+", key) or not arg.isprintable():
				bad.append(part)
			keys.add(key)
			refs.append("author " + arg)
		elif kind == "agent":
			if not arg or " " in arg or not arg.isprintable():
				bad.append(part)
			refs.append("agent " + arg)
		elif kind == "date":
			if not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)?)?", arg) or timefmt.parse_local(arg) is None:
				bad.append(part)
			refs.append("date " + arg)
		else:
			legacy = re.sub(r"\bafter (?=[qt][0-9]|version )", "", part.lower())
			for token in re.sub(r"\bversion ", "version=", legacy).split():
				ref = "version " + token[8:] if token.startswith("version=") else token.upper()
				if not (re.fullmatch(r"[QT][1-9][0-9]*", ref) or ref.startswith("version ") and replay._release_version(ref[8:])):
					bad.append(ref)
				refs.append(ref)
	if bad or not refs:
		raise KitError("--on needs Qn, Tn, version X.Y.Z, agent JOB, date ISO, or author KEY TEXT" + (f" (not: {', '.join(bad)})" if bad else ""))
	return list(dict.fromkeys(refs))
