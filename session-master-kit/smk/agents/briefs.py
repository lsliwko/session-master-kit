"""Agent briefs: skeleton, rules, model and effort lines, launch and continue."""
import json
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
from smk.agents import reviewers
from smk.agents import launch
from smk.agents import overview
from smk.agents import review_run
from smk.agents import registry
from smk.agents import status_files
from smk.agents import workdirs
from smk.providers.models import agent_launch_mode, job_length
from smk.session import file_locks
from smk.session import home
from smk.session import locking
from smk.session import master_lock
from smk.session import processes
from smk.session import running
from smk.base import signals
from smk.session.home import P
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


def _brief_tasks(job, tasks):
	"""Resolve explicit task numbers or a task-prefixed job and return its label and open tasks."""
	prefix = re.match(r"(?i)(?:t[0-9]+(?:-|$))+", job)
	named = [int(n) for n in re.findall(r"[Tt]([0-9]+)", prefix[0])] if prefix else []
	if re.fullmatch(r"[0-9]+", job):
		named = [int(job)]
	label = job[prefix.end():] if prefix else ("" if named else job)
	selected = list(dict.fromkeys(tasks or named))
	if named and not set(named).issubset(selected):
		raise KitError("Job task prefix disagrees with --task. Supply a label or matching task numbers.")
	if selected:
		ledger = access.current(_submod)
		opened = ledger.t_load()[1]
		for n in selected:
			ledger.t_find(n, opened)
	return label, selected


def _task_job(label, tasks):
	"""Use only allocated task IDs as the job's numeric prefix."""
	return "-".join([*(f"t{n}" for n in tasks), *([label] if label else [])])


def _brief_provider(provider, tasks):
	"""Return the target provider of a brief (PROVIDER, else the session's); exit when it is unknown or may not run one of TASKS."""
	# Resolve relative tiers in the target provider, independent of the master session's model.
	provider = provider or processes.session_provider() or P.env_provider_hint() or (master_lock.read_lock() or {}).get("provider") or P.DEFAULT_PROVIDER
	if provider not in P.PROVIDERS:
		raise KitError("Unknown provider: " + str(provider))
	from smk.usage import provider_quota
	warning = for_master(provider_quota, _submod).login_warning(home.STATE, provider)
	if warning:
		raise KitError(f"{provider}: {warning}")
	bound = None
	if tasks and len(tasks) > 1:	# the bindings of all tasks are read once
		access.current(_submod)
		from smk.ledger import archive, places
		if places.ledger_mode():
			bound = archive.task_only_providers()
	for n in tasks or ():	# a task bound to one provider (t-set --only-provider) is briefed only for that provider, and only while it is usable
		ok, why = access.current(_submod).task_provider_check(n, provider, None if bound is None else bound.get(n, ""))
		if not ok:
			raise KitError(why)
	return provider


def _brief_rule_kinds(kind, key=None):
	"""Master and design briefs read the full rules when these roles have no rule tags."""
	if kind is None:
		return None
	from smk.agents import hard_rules
	rules = for_master(hard_rules, _submod)
	if kind.lower() in ("master", "design") and kind.lower() not in rules.known_kinds() and rules.areas(key) is None:
		return None
	if kind.lower() == "text" and "text" not in rules.known_kinds() and "story" in rules.known_kinds():
		kind = "story"
	return rules.parse_kinds(kind, key)


LOW_INSTRUCTIONS = []	# lines quoting the low-reserve instructions of the providers below their floor (set by _recommend_brief)


def _recommend_brief(provider, model, tasks, kind, previous=None):
	"""Select a provider and model within task bindings, tier constraints and cached quota, with evidence for the first kind."""
	kind = (kind or "").lower() or (registry.task_category(tasks) if tasks else None) or ""
	from smk.agents import agent_context
	review = for_master(agent_context, _submod).is_review(kind)
	kind = kind.split(",")[0] or None
	protected = kind in ("design", "master")
	allowed = reviewers.reviewers() if review else None
	request = model or ("top" if protected else "mid")
	if allowed is not None and not protected:
		LOW_INSTRUCTIONS[:] = []
		chosen = provider or P.infer_provider_from_model(model or "") or reviewers.pick(strict=False,
			usable=lambda name: next((why for ok, why in (access.current(_submod).task_provider_check(n, name) for n in tasks or ()) if not ok), None))
		try:
			reviewers.check("review", chosen, model)
		except ValueError as exc:
			raise KitError(str(exc))
		return _brief_provider(chosen, tasks), request
	if provider:
		provider = _brief_provider(provider, tasks)
		if not protected:
			return provider, request
		try:
			reviewers.check(review and "review", provider, model)
		except ValueError as exc:
			raise KitError(str(exc))
	master = processes.session_provider() or P.env_provider_hint() or (master_lock.read_lock() or {}).get("provider") or P.DEFAULT_PROVIDER
	settings = P.saved_settings(home.STATE, home.CONFIG)
	from smk.usage import provider_quota
	pq = for_master(provider_quota, _submod)
	notes = []
	order, quotas = ([provider], {}) if provider else pq.cached_order(home.STATE, home.CONFIG, settings, master, kind=kind, notes=notes)
	LOW_INSTRUCTIONS[:] = [n for n in notes if "low-reserve instructions: " in n]
	for note in notes:
		print(f"# master.py brief: {note}" + (f"; next eligible: {order[0]}" if order and ("reserved" in note or "below" in note and "low-reserve" not in note) else ""), file=sys.stderr)
	tiers = P.model_tiers(home.CONFIG, settings)
	if not provider and model and model not in ("top", "deep", "mid", "light"):
		target = P.infer_provider_from_model(model)
		if target:
			order = [p for p in order if p == target or model in tiers[p].values()]
	if tasks:
		only = access.current(_submod).task_only_providers()
		order = [p for p in order if all(not only.get(n) or only[n] == p for n in tasks)]
	if allowed is not None:
		order = [p for p in order if p in allowed]
	if protected and request not in ("top", "deep"):
		order = [p for p in order if P.premium_tier(request, p, tiers)]
		if not order:
			raise KitError("master and design jobs require a top or deep model")
	if protected or request in ("top", "deep"):
		rules = settings.get("provider_rules") or {}
		order = [p for p in order if (rules.get(p) or {}).get("complexity", P.provider(p).DEFAULT_RULE.get("complexity"))
		         in ("high", "very_high")]
	if not order:
		raise KitError("brief: no eligible provider with quota remaining for this job" + "".join(f"\n  {n}" for n in notes))
	if provider:
		return provider, request
	from smk.usage import model_feedback
	feedback = for_master(model_feedback, _submod)
	project = ((home.PROJECTS.selected or "home") if home.PROJECTS else None)
	table, label = feedback.project_table(kind, project) if kind else ([], "")
	rows = feedback.supported(table)
	best = None
	for p in order:
		if quotas.get(p, {}).get("status") == "unknown" and p not in P.LOCAL_PROVIDERS and quotas.get(order[0], {}).get("status") == "ok":
			continue
		for row in rows:
			if row["provider"] != p or (best and best["quality"] >= row["quality"]):
				continue
			candidate = row["model"]
			if model or protected:
				if candidate != tiers[p].get(request, request):
					continue
			elif P.premium_tier(candidate, p, tiers) or candidate == tiers[p]["light"]:
				continue
			best = row
	p = best["provider"] if best else order[0]
	chosen = best["model"] if best and not model and not protected else request
	if previous and previous[0] == p and not model:
		chosen = previous[1]
		best = next((r for r in rows if r["provider"] == p and r["model"] == chosen), None)
	evidence = label if label and not best else "too few runs"
	if best:
		mix = ", ".join(f"{n} {key}" for key, n in best["counts"].items())
		evidence = f"{kind} quality {best['quality']:.0%} over {best['judged']} judged runs ({mix})" + (f", {label}" if label else "")
	print(f"# master.py brief: recommend {p} / {tiers[p].get(chosen, chosen)} by quality then quota "
	      f"({evidence}, {pq.quota_label(p, quotas)})", file=sys.stderr)
	return _brief_provider(p, tasks), chosen


def _brief_model(job, model, provider, reason, tasks, register, effort=None, *, reasons=None):
	"""Return (model, text of the MODEL line, effort) for MODEL; a top or deep tier needs REASON and, with REGISTER, TASKS
	in the ledger, where the reason is recorded."""
	settings = P.saved_settings(home.STATE, home.CONFIG)
	tiers = P.model_tiers(home.CONFIG, settings)
	requested = model.strip().lower() or "mid"
	model = P.resolve_model_tier(requested if requested in tiers[provider] else model, provider, home.CONFIG, settings)
	try:
		effort = (P.model_tier_efforts(home.CONFIG, settings).get(provider, {}).get(requested, "") if effort is None
		          else P.validate_effort(provider, model, effort))
	except ValueError as exc:
		raise KitError(str(exc))
	tier = requested if requested in ("top", "deep") else P.premium_tier(model, provider, tiers)
	if tier:
		reason = " ".join((reason or "").split())
		if not 20 <= len(reason) <= 500:
			raise KitError("--model fable needs --fable-reason or --model-reason (20–500 characters)" if P.family_tier(model) == "deep" else
			         "Top and deep sub-agents need --model-reason (20–500 characters)")
		if register and not tasks:
			raise KitError("Top and deep sub-agents need --task N[,N] for the justification")
		if register:
			# Check the whole group before writing. Use normal master-fenced ledger writes.
			ledger = access.current(_submod)
			known = {ev.get("id") for ev in ledger.ledger_events(False) if ev.get("kind") == "t" and ev.get("event") == "add"}
			if any(n not in known for n in tasks):
				raise KitError("Each top or deep sub-agent task must exist in the task ledger")
			if reasons is not None:
				ledger.master_only_write("model justification")
				reasons.extend(dict(kind="t", event="model_reason", id=n, agent=job, provider=provider,
				                    model=model, tier=tier, reason=reason) for n in tasks)
	return model, f"{model} (reason: {reason})" if tier else model, effort


BRIEF_MODEL_LINE = re.compile(r"(?m)^[^\w\r\n]*(?:\d+\.[ \t]*)?[^\w\r\n]*MODEL:[ \t]*([A-Za-z0-9][^\r\n]*)\r?$")
BRIEF_EFFORT_LINE = re.compile(r"(?m)^[ \t]*EFFORT: ([a-z0-9_-]+)\.")
TEXT_KINDS = {"story", "text", "docs"}
TEXT_BRIEF = """<Project> repo <absolute path>.
0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file.
   Your status file (path under THIS JOB below): log milestones there and finish with STATUS: DONE or STATUS: FAILED plus the reason.
3. CHECKS
   Read the changed text in context and verify it follows the task and the writing guide. Run the text checks called for by the task.
7. REPORT: Six lines headed DONE, CHECKS, JUDGEMENT CALLS, RULES, QUESTIONS and COST; with no question write exactly `QUESTIONS: none`. List the changed files and checks run in the status file.

THIS JOB: <job>
   Then read: the writing guide for the files in scope.
   Status file: docs/agent-status/<job>-<yyyymmdd>.md.
   WORK DIR: <work directory>
8. MODEL: <mid | light | top | deep>
2. TASK
<task details>"""


def _text_brief_tasks(ledger, tasks, label):
	"""Use the linked tasks' text and amendments as the compact brief's scope."""
	if not tasks:
		return label.replace("-", " ")
	opened = ledger.t_load()[1]
	details = []
	for n in tasks:
		entry = ledger.t_find(n, opened)
		title = entry.splitlines()[0][4:]
		body = ledger._question_text(entry, "Task")
		details.append("\n".join([title, body if body != title.partition(" | ")[2] else "",
		                         *re.findall(r"(?m)^- " + ledger.AMEND_KEY + r": (.*(?:\n[ \t].*)*)", entry)]).strip())
	return "\n\n".join(details)


def _length(length, kind):
	"""job_length, a bad LENGTH being a refusal of the command."""
	try:
		return job_length(length, kind)
	except ValueError as exc:
		raise KitError(str(exc), code=2)


def _launch_preference(provider, length="long"):
	"""Translate the project's preference for jobs of LENGTH into advice the current host can use."""
	mode = agent_launch_mode(provider, P.saved_settings(home.STATE, home.CONFIG), length)
	if mode == "auto":
		return None
	if mode != "process" and provider == processes.session_provider():
		prov = P.provider(provider)
		if prov and mode in prov.NATIVE_AGENT_LAUNCHES:
			tool, options = prov.NATIVE_AGENT_LAUNCHES[mode]
			return dict(mode="native", context=mode.partition("_")[2], tool=tool, options=dict(options))
	return dict(mode="process", tool="agent-run", options={})


def _brief_launch_hint(provider, length, why):
	"""Keep launch advice with the master, outside the worker prompt."""
	print(f"# master.py brief: {length} job ({why})", file=sys.stderr)
	pref = _launch_preference(provider, length)
	if not pref:
		return
	if pref["mode"] == "process":
		print(f"# master.py brief: prefer a separate process via agent-run JOB FILE --provider {provider} --length {length}.", file=sys.stderr)
		return
	args = ", ".join(f"{key}={json.dumps(value)}" for key, value in pref["options"].items())
	tool = pref["tool"] + (f"({args})" if args else "")
	print(f"# master.py brief: prefer {tool} with {pref['context']} context and a self-contained brief. "
	      "Use agent-run if unavailable.", file=sys.stderr)


def _brief_effort_text(text, provider, model, effort):
	"""Add the launch instruction immediately after the model line for a non-Auto effort."""
	if not effort:
		return text
	prov = P.provider(provider)
	if provider == "claude":
		instruction = f"Set the Agent tool's `effort` field to `{effort}`."
	else:
		args = " ".join(PC.quote_arg(arg) for arg in prov.effort_args(model, effort))
		cli = prov.EFFORT_CLI or prov.SUBAGENT_CLI or prov.BINS[0]
		instruction = f"Use `{args}` with `{cli}`."
	return BRIEF_MODEL_LINE.sub(lambda line: line[0] + f"\n   EFFORT: {effort}. {instruction}", text, count=1)


def _brief_context_text(text, provider, model, limit):
	"""Put the effective context limit and handoff instructions in the brief."""
	cap, _ = P.agent_limits(home.CONFIG, provider, model, P.saved_settings(home.STATE, home.CONFIG), limit.get("tokens"))
	if P.safe_int(os.environ.get("CONTEXT_CAP_TOKENS"), 0) > 0:
		reason = "environment override"
	else:
		reason = limit["reason"] if limit else "configured default"
	line = f"   CONTEXT: {cap:,} tokens ({reason})."
	if P.BRIEF_CONTEXT_LINE.search(text):
		return P.BRIEF_CONTEXT_LINE.sub(lambda m: line + ("\r" if m[0].endswith("\r") else ""), text, count=1)
	handoff = ("   At your context limit, finish if under about 30k tokens of work remain; never hand over earlier. Else note steps done, files, "
	           "decisions, file:lines to read, next command, processes; end with `STATUS: HANDOFF` for `master.py brief JOB --continue`.")
	legacy = re.compile(r"(?m)^([ \t]*CONTEXT:) above ~?200(?:k|000) tokens[^\n]*")
	if legacy.search(text):
		return legacy.sub(lambda m: line + "\n   At your context limit" + m[0][m[0].find(" tokens") + len(" tokens"):], text, count=1)
	model_line = BRIEF_MODEL_LINE.search(text)
	if not model_line:
		return line + "\n" + handoff + "\n" + text
	effort_line = re.match(r"\n[ \t]*EFFORT: [^\n]+", text[model_line.end():])
	pos = model_line.end() + (effort_line.end() if effort_line else 0)
	return text[:pos] + "\n" + line + "\n" + handoff + text[pos:]


def _brief_run_context(text, provider, model, registered):
	"""Resolve the final prompt and registry assignment with the actual launch model."""
	named = P.BRIEF_CONTEXT_LINE.search(text)
	limit = P.brief_context_limit(text) if named and named[2] != "environment override" else registered or {}
	limit = P.narrow_derived_limit(provider, model, home.CONFIG, limit)
	return (_brief_context_text(text, provider, model, limit) if named or limit else text), limit


CONTINUE_BRIEF = """0. RULES: Read {rules} first (whole) and write `Hard rules read: {rules}` as a new line in the status file.
You continue the job {job} in the project {repo}. An earlier agent stopped before the end ({state}); its work stays as it is.
1. Read the status file whole. Status file: {status}. Append to it, never overwrite it: one dated line per milestone.
2. Read the original brief: {original}. Its goal, checks, limits and report format are valid for you too.
3. Read first ONLY the file:lines the status file names under "Read first", more only when a step needs it. Before the first edit check
   that its changed files have the changes and its processes are finished, or yours to watch or stop. Then run its "Next command".
4. Do NOT redo done steps. Continue with "Open steps", in order; save an early draft of the next deliverable or findings.
5. WORK DIR: {work_dir}
   COPY (the project copy the earlier agent edited): {copy}
   TASKS: {tasks}
6. When you finish: the report in the original brief's format; the LAST line of the status file is `STATUS: DONE` (or
   `STATUS: FAILED <why>`; `STATUS: HANDOFF` at your context limit, never earlier).
   STOP AFTER: the remaining acceptance checks in the original brief and the final status report.
7. MODEL: {model}
"""


BRIEF_COPY_LINE = re.compile(r"(?m)^[ \t]*(?:[-*] )?COPY(?: \([^\n)]*\))?:[ \t]*([^\n]+)", re.I)


def _brief_copy_text(job, path, source=None):
	"""Give the agent the edit path, the search command for the copy and the master the merge command."""
	try:	# the project folder the copy was made from, "." for the whole project or a source outside it
		folder = os.path.relpath(os.path.realpath(source), os.path.realpath(home.REPO)).replace(os.sep, "/") if source else "."
	except ValueError:	# another drive
		folder = "."
	folder = "." if folder.startswith("..") else folder
	import shlex
	search = f"SESSION_MASTER_SEARCH_COPY={shlex.quote(str(path))}" + (f" SESSION_MASTER_SEARCH_PREFIX={shlex.quote(folder)}" if folder != "." else "")
	return (f"   COPY: {path}\n"
	        + (f"   COPY SOURCE: {source}\n" if source else "")
	        + "   Make all project edits in the copy. Git is read-only for agents.\n"
	        + f"   SEARCH THE COPY: {search} python3 -I {home.KIT_REL}/code-search.py q \"...\" (same for doc-search.py), run from {home.REPO}.\n"
	        + f"   Resolve relative status paths from the copy and the rules and brief from {home.REPO}. The master merges there with `master.py merge-copies {job}`.")


def _brief_make_copy(job, wdir, source, default, max_bytes, retry, locked=False):
	"""Create or reuse the registered copy before saving the brief or task."""
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, _submod)
	try:
		if not locked:
			os.makedirs(home.STATE, exist_ok=True)
			with open(master_lock.GUARD, "a+") as guard:
				locking.lock_ex(guard)
				return _brief_make_copy(job, wdir, source, default, max_bytes, retry, locked=True)
		reg = copies.read_registry()
		known = (reg.get(job) or {}).get("path")
		if known and os.path.isdir(known):
			info = copies.copy_info(job, reg)
			if source and not copies._same(source, info.get("source")):
				raise KitError(f"brief {job}: the existing copy was made from {info.get('source')}, requested {source}")
			return info["path"], info["source"]
		source = source or default
		dest = os.path.join(wdir, "copy")
		exclude = (*workdirs._work_roots(), wdir)
		if max_bytes is not None and copies.size_above(source, dest, max_bytes, exclude):
			command = " ".join(PC.quote_arg(a) for a in [*retry, "--copy", source])
			raise KitError(f"brief {job}: automatic copy exceeds {max_bytes} bytes; run explicitly: "
			         f"master.py brief {command}")
		if copies.make_copy(job, source, dest, exclude=exclude, locked=True):
			raise KitError(code=1)
		return dest, source
	except (OSError, copies.MergeStop) as ex:
		raise KitError(f"brief {job}: copy failed ({ex})")


def _job_project(job, tasks=None):
	"""The project key of the job JOB with TASKS (without TASKS those of its name)."""
	if not home.PROJECTS:
		return "home"
	return registry.project_for_tasks(list(tasks or registry.infer_tasks(job)[0]))


def copy_prewarm(jobs, source=None):
	"""Prepare the copies of final job names without creating tasks, briefs or agent registrations."""
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, _submod)
	prepared = []
	for job in jobs:
		workdirs.check_job_name(job)
		if not copies.JOB_NAME.fullmatch(job):
			raise KitError(f"invalid copy job name {job!r}", code=2)
		label, tasks = _brief_tasks(job, None)
		name = _task_job(label, tasks) if tasks else job
		key = registry.project_for_tasks(tasks) if home.PROJECTS else "home"
		default = copies.default_source(home.PROJECTS.folder(key) if home.PROJECTS else None)
		prepared.append((name, default))
	source = copies._abs(source) if source else None
	if source and not os.path.isdir(source):
		raise KitError(f"copy-prewarm: source {source} is not a folder")
	for job, default in dict.fromkeys(prepared):
		from smk.agents import agent_messages
		previous = for_master(agent_messages, _submod)._entry(job) or {}
		wdir = workdirs.make_work_dir(job, previous.get("work_dir"), key=_job_project(job))
		path, _ = _brief_make_copy(job, wdir, source, default, None, None)
		print(f"ready: {job} -> {path}")


def brief_continue(job, model=None, owner=None, register=True, tasks=None, provider=None, reason=None, write=None, kind=None, effort=None, context_limit=None, context_reason=None):
	"""Write the short brief of the agent that continues JOB after `STATUS: HANDOFF` (also FAILED, PARTIAL, or the owner session is gone).

	Job name, status file, work folder, copy and tasks stay the same. The brief goes to briefs_dir/JOB-continue[-N].md (WRITE: to that
	file; tooling.brief_write false: printed only). MODEL: else the MODEL line of the original brief, else `mid`. KIND: else the kinds
	of the original brief. With REGISTER the successor replaces the registry entry and a line in the status file ends the handoff state.
	"""
	workdirs.check_job_name(job)
	from smk.agents import agent_context
	context = for_master(agent_context, _submod)
	manual = context.manual_limit(context_limit)
	old = next((e for e in reversed(running.read_procs()) if e.get("kind") == "agent" and job in (e.get("agent"), e.get("agent_id"))), {})
	job = old.get("agent") or job
	numbers = list(tasks or old.get("tasks") or registry.infer_tasks(job)[0])
	known = bool(old or numbers or (home.PROJECTS and home.PROJECTS.selected))
	key = registry.project_for_tasks(numbers, status_files.entry_key(old) if old else None)
	named = dict(old, tasks=numbers) if old else {}	# --task also tells the project of an entry without one
	try:
		spath = (status_files.status_abspath(named, strict=True) if old.get("status") else
		         status_files.find_status(job, key if known else None))
	except KitError as ex:
		raise KitError(f"brief {job} --continue: {ex}" + ("" if known else ", or for this command the project with --task N"))
	key = key if known else status_files.file_project(spath) or key	# without an entry and a task the file tells the project
	if home.PROJECTS and write and home.PROJECTS.of(write) not in (None, "home", key):
		raise KitError("brief file inside another project")
	status = old.get("status") if old.get("status") and status_files.file_project(spath) in (None, "home") else status_files.shown(spath)
	PC.checked_write_path(spath)
	if not os.path.isfile(spath):
		raise KitError(f"brief {job} --continue: no status file {status}: nothing to continue (use `brief {job}`)")
	final = status_files.status_final(spath, decorated=True) or ""
	if final.startswith("STATUS: DONE"):
		raise KitError(f"brief {job} --continue: the status file ends with `STATUS: DONE`; for follow-up work use `brief NEWJOB --continues {job}`")
	state = registry.agent_state(named) if old else "HANDOFF" if status_files.status_handoff(status) else "not registered"
	if state in registry.execution.RESERVED and not old.get("archived"):
		raise KitError(f"brief {job} --continue: the agent is still RUNNING; wait for `STATUS: HANDOFF` in {status}, or stop it and use "
		         f"`archive {job} --force --keep-dir` first")
	bdir = status_files.briefs_folder(key)
	wdir = old.get("work_dir") if os.path.isdir(old.get("work_dir") or "") else workdirs.make_work_dir(job, key=key)
	paths = [status_files.find_brief(job, key) or "", os.path.join(status_files.job_tools(job), "brief.md")]
	if wdir:
		paths.insert(0, os.path.join(wdir, "brief.md"))
	if old.get("brief_path"):
		paths.insert(0, old["brief_path"])
	original = next((p for p in paths if os.path.isfile(p)), None)
	first = ""
	if original:
		with open(original, encoding="utf-8", errors="replace") as f:
			first = f.read()
	wpath = os.path.abspath(os.path.expanduser(write)) if write else os.path.join(bdir, job + "-continue.md")
	if write and os.path.exists(wpath):
		raise KitError(f"--write {write}: file exists, not overwritten (nothing written, nothing registered)")
	n = 1
	while os.path.exists(wpath):
		n += 1
		wpath = os.path.join(bdir, "%s-continue-%d.md" % (job, n))
	kind = kind or next(iter(re.findall(r"rules --kind ([a-z,]+)", first)), None) or old.get("job_kind")
	kinds = _brief_rule_kinds(kind, key)
	tasks = list(tasks or old.get("tasks") or [])
	line = BRIEF_MODEL_LINE.search(first)
	original_model = line.group(1).split()[0] if line else None
	source = old.get("provider") or P.infer_provider_from_model(original_model)
	provider, request = _recommend_brief(provider, model, tasks, kind, (source, original_model) if original_model else None)
	reasons = []
	if model or not line or (source and source != provider):
		model, display, effort = _brief_model(job, request, provider, reason, tasks, register, effort, reasons=reasons)
	else:
		model = original_model
		display = line.group(1).strip()
		prior = BRIEF_EFFORT_LINE.search(first)
		try:
			effort = P.validate_effort(provider, model, effort if effort is not None else old.get("brief_effort", prior[1] if prior else ""))
		except ValueError as exc:
			raise KitError(str(exc))
	from smk.agents import hard_rules as hard_rules_module
	hard_rules = for_master(hard_rules_module, _submod)
	rules = hard_rules.rules_file()
	if key != "home":
		rules = hard_rules.rules_path(key)
		status = spath
	from smk.copies import copies as copies_module
	copies = for_master(copies_module, _submod)
	copy = (copies.read_registry().get(job) or {})
	copy_path = copy.get("path")
	text = CONTINUE_BRIEF.format(
		job=job, repo=home.PROJECTS.folder(key) if home.PROJECTS else home.REPO, state=final or state, rules=rules, status=status, model=display,
		original=(original if key != "home" else home.rel_repo_path(original)) if original else "<path of the original brief>", work_dir=wdir or "none",
		copy=copy_path or "none (work in the project as the original brief says)",
		tasks=", ".join("T%d" % t for t in tasks) or "none linked")
	if copy_path:
		text = BRIEF_COPY_LINE.sub(lambda _m: _brief_copy_text(job, copy_path, copy.get("source")), text, count=1)
	faults = os.path.join(wdir, "faults.md") if wdir else ""
	if os.path.isfile(faults):
		text = text.rstrip("\n") + ("\nFAULT LIST: read %s before anything else; your report names every fault in it, or strikes it there with the "
		                             "reason.\n" % faults)
	text = _brief_effort_text(text, provider, model, effort)
	limit = context.choose(provider, model, tasks, kind, manual, old.get("context_limit") or P.brief_context_limit(first), context_reason)
	text = _brief_context_text(text, provider, model, limit)
	if kinds:
		text = hard_rules.brief_text(text, kinds, key=key)
	if context.is_review(kind):
		text = review_run.with_line(text)
	if key != "home":
		text = home.PROJECTS.instructions(key) + text
	if not write and not home.tooling("brief_write", key):
		print(text)
		where = "printed above"
	else:
		os.makedirs(os.path.dirname(wpath), exist_ok=True)
		try:
			with open(wpath, "x", encoding="utf-8") as f:
				f.write(text)
		except FileExistsError:
			raise KitError(f"{wpath}: file exists, not overwritten")
		where = write or status_files.shown(wpath)
		print(f"# master.py brief: brief of the successor written to {where}")
	length, why = (old.get("length"), "kept from the earlier run") if old.get("length") else _length(None, kind)
	_brief_launch_hint(provider, length, why)
	if not original:
		print(f"# master.py brief: no original brief of {job} found: fill its path in point 2", file=sys.stderr)
	if not register:
		return
	owner = owner or (master_lock.read_lock() or {}).get("name") or "master"
	overview.load_warnings(skip_agent=job)
	registry.agent_add(owner, job, f"continue {job} (registered by master.py brief, model {display.split(' ')[0]})", status, quiet=True, tasks=tasks,
	          work_dir=wdir, fresh=True, reasons=reasons, provider=provider, model=model, effort=effort, job_kind=(kind or "").split(",")[0] or None,
	          context_limit=limit, length=length, status_root=old.get("status_root"), continues=list(dict.fromkeys([*old.get("continues", []), status])))
	if old.get("agent_id"):	# file claims the stopped agent made under its own id would block the successor
		file_locks.unlock_files(old["agent_id"], quiet=True)
	with PC.protected_append(spath, create=False) as f:
		f.seek(max(0, f.seek(0, os.SEEK_END) - 8192))
		data = f.read(8192)
		nl = "\r\n" if b"\r\n" in data else "\n"
		f.write(((nl if data and not data.endswith(b"\n") else "") + "- %s successor briefed: %s%s" % (timefmt.format_local(fmt="%Y-%m-%d %H:%M"), where, nl)).encode())
	print(f"# master.py brief: registered agent {job} (owner {owner}, status file {status}): start the successor with this brief now", file=sys.stderr)


def _brief_parse(a):
	"""Check the arguments and the files they name: every exit that needs nothing but the arguments."""
	context_limit, continues, job, kind, register_only, repo, retry, tasks, write = a.context_limit, a.continues, a.job, a.kind, a.register_only, a.repo, a.retry, a.tasks, a.write
	workdirs.check_job_name(job)
	retry = retry or [job]
	from smk.agents import agent_context
	context = for_master(agent_context, _submod)
	manual = context.manual_limit(context_limit)
	label, tasks = _brief_tasks(job, tasks)
	key = registry.project_for_tasks(tasks) if home.PROJECTS else "home"
	target = home.PROJECTS.owner(os.path.expanduser(repo)) if home.PROJECTS and repo else None
	if target and not tasks and not home.PROJECTS.selected:	# no task names a project: that of the folder
		key = target
	if home.PROJECTS and write and home.PROJECTS.of(write) not in (None, "home", key):
		raise KitError("brief file inside added project")
	if home.PROJECTS and key != "home":
		if repo and target != key:
			raise KitError("--repo conflicts with task project " + key)
		repo = repo or home.PROJECTS.folder(key)
	# every exit that depends only on the arguments comes before the first side effect (work folder, ledger event, registry)
	if write and not register_only and os.path.exists(os.path.abspath(os.path.expanduser(write))):
		raise KitError(f"--write {write}: file exists, not overwritten (nothing written, nothing registered)")
	if repo and not os.path.isdir(os.path.abspath(os.path.expanduser(repo))):
		raise KitError(f"--repo {os.path.abspath(os.path.expanduser(repo))}: no such folder")
	prior_statuses = []
	for c in [x for x in (continues or "").split(",") if x]:
		cp = status_files.find_status(c)
		if not os.path.exists(cp):
			raise KitError(f"--continues {c}: no status file {status_files.shown(cp)}")
		prior_statuses.append(status_files.shown(cp))
	kinds = _brief_rule_kinds(kind, key)
	a.context, a.key, a.kinds, a.label, a.manual, a.prior_statuses, a.repo, a.retry, a.tasks = context, key, kinds, label, manual, prior_statuses, repo, retry, tasks


def _template_path(key):
	"""Brief template of project KEY: `tooling.template` at home; an added project's `brief_template`, else the kit's own, never the home's."""
	if home.PROJECTS and key in home.PROJECTS.rows and key != "home":
		return home.PROJECTS.own_file(key, "brief_template") or os.path.join(home.KIT_DIR, "templates", "brief-template.md")
	return os.path.join(home.REPO, home.TOOLING.get("template") or home.KIT_REL + "/templates/brief-template.md")


def _brief_decide(a):
	"""Decide tasks, job name, rule kinds, template, provider, model, work folder and copy (registers the task and the model)."""
	copy, effort, job, key, kind, kinds, label, model, no_work_dir, provider, reason, register, register_only, repo, retry, tasks, work_dir = a.copy, a.effort, a.job, a.key, a.kind, a.kinds, a.label, a.model, a.no_work_dir, a.provider, a.reason, a.register, a.register_only, a.repo, a.retry, a.tasks, a.work_dir
	ledger = access.current(_submod)
	project = key if home.PROJECTS else None
	if register and not tasks:
		existing = ledger._brief_task_number(ledger.t_load()[1], label, ledger._project_arg(project))
		if existing is not None:
			tasks = [existing]
	if tasks:
		job = _task_job(label, tasks)
	category = registry.task_category(tasks) if kind is None and tasks else None
	if category in TEXT_KINDS:
		kinds = _brief_rule_kinds(category)
		kind = category
	compact = bool(kinds and TEXT_KINDS.issuperset(kinds))
	reviewers.name_warning(job, ",".join(kinds) if kinds else kind)
	provider, model = _recommend_brief(provider, model, tasks, ",".join(kinds) if kinds else kind)
	tpl_path = _template_path(key)
	if compact:
		template = TEXT_BRIEF
	else:
		with open(tpl_path, encoding="utf-8") as f:
			m = re.search(r"(?s)```\n(.*?)\n```", f.read())
		if not m:
			raise KitError(f"no ``` block in {tpl_path}")
		template = m[1]
	brief_config = home.CONFIG.get("brief")
	brief_config = brief_config if isinstance(brief_config, dict) else {}
	auto_kinds = brief_config.get("auto_copy_kinds") or []
	auto_copy = (copy is None and isinstance(auto_kinds, list) and not (register_only or no_work_dir) and
	             any(k in auto_kinds for k in (kinds or [kind or category]) if k))
	make_copy = bool(copy or auto_copy)
	if make_copy and (register_only or no_work_dir):
		raise KitError("--copy needs a brief and a work folder; remove --register-only or --no-work-dir")
	max_bytes = brief_config.get("auto_copy_max_bytes", 2 << 30) if auto_copy else None
	if auto_copy and (type(max_bytes) is not int or max_bytes < 0):
		raise KitError("brief.auto_copy_max_bytes must be a non-negative integer")
	requested_model = model
	a.reservation, a.reasons = {}, []
	model, display, effort = _brief_model(job, model, provider, reason, tasks, register, effort, reasons=None if make_copy else a.reasons)
	a.context.require(provider, model, a.manual, ",".join(kinds) if kinds else kind or category, a.context_reason)	# top/deep jobs name their limit; before any state is written
	wdir, copy_paths = None, None

	def prepare_copy(name, locked=False):
		"""Use the final job name for both the work folder and the copy registry."""
		nonlocal wdir, copy_paths
		from smk.copies import copies as copies_module
		copies = for_master(copies_module, _submod)
		if not copies.JOB_NAME.fullmatch(name):
			raise KitError(f"brief: invalid copy job name {name!r}")
		from smk.agents import agent_messages
		previous = for_master(agent_messages, _submod)._entry(name) or {}
		try:
			wdir = workdirs.make_work_dir(name, work_dir or previous.get("work_dir"), key=_job_project(name, tasks))
		except OSError as ex:
			raise KitError(f"brief {name}: cannot create work folder ({ex})")
		requested = copies._abs(copy) if isinstance(copy, str) else None
		default = copies.default_source(os.path.abspath(os.path.expanduser(repo)) if repo else None)
		copy_paths = _brief_make_copy(name, wdir, requested, default, max_bytes, retry, locked=locked)

	if register and not tasks:
		def before_add(n):
			"""Prepare an agent reservation and optional working copy before adding the task."""
			name = _task_job(label, [n])
			if make_copy:
				prepare_copy(name, locked=True)
			a.reservation.update(agent=name, provider=provider, model=model)
			if effort is not None:
				a.reservation["effort"] = effort
			from smk.usage import reporting
			job_kind = kinds[0] if kinds else kind or for_master(reporting, _submod).infer_category([name], label)
			if job_kind:
				a.reservation["agent_kind"] = job_kind
			return a.reservation
		tasks = [ledger.t_add(label, label, source="brief", category=kinds[0] if kinds else None, project=project, reuse_brief=True,
		                      before_add=before_add)]
		job = _task_job(label, tasks)
		_brief_provider(provider, tasks)
	elif make_copy:
		prepare_copy(job)
		if register:
			_brief_model(job, requested_model, provider, reason, tasks, True, effort, reasons=a.reasons)
	if not make_copy:
		wdir = workdirs.make_work_dir(job, work_dir, no_work_dir, key=_job_project(job, tasks))
	a.compact, a.copy_paths, a.display, a.effort, a.job, a.kind, a.kinds, a.ledger, a.model, a.provider, a.tasks, a.template, a.wdir = compact, copy_paths, display, effort, job, kind, kinds, ledger, model, provider, tasks, template, wdir


def _earlier_orders(key, tasks, ledger):
	"""A single bounded, local lookup. A brief never waits for a refresh or starts one."""
	cfg = home.CONFIG.get("log_search")
	if not isinstance(cfg, dict) or cfg.get("in_briefs") is False:
		return ""
	cmd = [sys.executable, "-I", os.path.join(home.KIT_DIR, "log-search.py"), "decided", "--brief",
	       "--project", key, "--limit", "8", *("T%d" % n for n in tasks)]
	try:
		env = dict(os.environ, MASTER_LEDGER_FILE=os.path.abspath(ledger.ledger_path()))
		result = subprocess.run(cmd, cwd=home.REPO, env=env, capture_output=True, encoding="utf-8", timeout=10, check=True)
	except (OSError, UnicodeError, subprocess.SubprocessError) as error:
		reason = "10 second timeout" if isinstance(error, subprocess.TimeoutExpired) else "log index unavailable"
		print(f"# master.py brief: omitted earlier orders ({reason})", file=sys.stderr)
		return ""
	lines = result.stdout.splitlines()[:8]
	return "\n\nEarlier orders of the author\n" + "\n".join("- " + line for line in lines) if lines else ""


def _brief_fill(a):
	"""Fill the template with job, paths, rules, model, effort, context limit, earlier status files and pitfalls."""
	board, compact, context, continues, copy_paths, display, effort, job, key, kind, kinds, label, ledger, manual, model, provider, repo, tasks, template, wdir = a.board, a.compact, a.context, a.continues, a.copy_paths, a.display, a.effort, a.job, a.key, a.kind, a.kinds, a.label, a.ledger, a.manual, a.model, a.provider, a.repo, a.tasks, a.template, a.wdir
	from smk.agents import hard_rules
	rules_module = for_master(hard_rules, _submod)
	rules = rules_module.rules_name(key) if key != "home" else rules_module.rules_file()
	b = template.replace("docs/hard-rules.md", rules)
	if compact:
		b = b.replace("<work directory>", wdir or "none")
		if not repo:
			b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(home.REPO)} repo {home.REPO}.")
			b = b.replace("Status file: docs/agent-status/", f"Status file: {os.path.dirname(status_files.default_status(job))}/", 1)
	if re.search(r"-\d{8}$", job):	# job already dated: no doubled date in the status file name
		b = b.replace("<job>-<yyyymmdd>", job)
	b = b.replace("<job>", job).replace("<yyyymmdd>", time.strftime("%Y%m%d"))
	if wdir:
		b = re.sub(r"<absolute path of [^\n<>]*(?:<[^\n<>]*>[^\n<>]*)*?/agents/" + re.escape(job) + ">", lambda _m: wdir, b)
		print(f"# master.py brief: work dir {wdir}", file=sys.stderr)
	if kinds:
		b = rules_module.brief_text(b, kinds, absolute=bool(repo), key=key)
	if repo:	# T80: brief for work in ANOTHER repo/worktree; status file, registry and hard rules stay in this (coordination) project
		repo = os.path.abspath(os.path.expanduser(repo))
		if not os.path.isdir(repo):
			raise KitError(f"--repo {repo}: no such folder")
		held = "status file, registry and hard rules" if key == "home" else "registry" if home.PROJECTS.own_file(key, "hard_rules") else "registry and hard rules"
		scope = f"coordination project {home.REPO} holds the {held}"
		b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(repo)} repo {repo} ({scope if copy_paths else 'work ONLY there; ' + scope}).")
		b = b.replace(f"Read {rules} first", f"Read {os.path.join(home.REPO, rules)} first", 1)
		b = b.replace("Status file: docs/agent-status/", f"Status file: {PC.posix_path(status_files.status_dir(key))}/", 1)
	if copy_paths:
		b = b.replace("<Project> repo <absolute path>.", f"{os.path.basename(home.REPO)} repo {home.REPO}.")
		block = _brief_copy_text(job, *copy_paths)
		work_line = re.search(r"(?m)^[ \t]*(?:6\. ENV: )?WORK DIR\b", b)
		if work_line:
			b = b[:work_line.start()] + block + "\n" + b[work_line.start():]
		else:
			b += "\n\n" + block
	b = re.sub(r"<(?:top \| sonnet \| haiku(?: \| fable)?|mid \| light \| top \| deep)>", lambda _m: display, b)
	b = _brief_effort_text(b, provider, model, effort)
	limit = context.choose(provider, model, tasks, ",".join(kinds) if kinds else kind, manual, why=a.context_reason)
	b = _brief_context_text(b, provider, model, limit)
	# earlier status files of this job / board
	toks = {workdirs._norm(job), workdirs._norm(job.split("-")[0])} | ({workdirs._norm(board)} if board and not compact else set())
	toks = {t for t in toks if len(t) >= 4}
	files = sorted((p for p in status_files.project_files(key) if any(t in workdirs._norm(os.path.basename(p)) for t in toks)),
	               key=os.path.getmtime, reverse=True)[:3 if compact else 15]
	# --continues JOB puts that job's status file first (a plain name match can rank an unrelated job above it)
	for c in reversed([x for x in (continues or "").split(",") if x]):
		cp = status_files.find_status(c)
		if not os.path.exists(cp):
			raise KitError(f"--continues {c}: no status file {status_files.shown(cp)}")
		files = [cp] + [p for p in files if os.path.normpath(p) != os.path.normpath(cp)]
	earlier = ("; earlier status files of this job/board (newest first, read the newest 2-3): " +
	           ", ".join(status_files.shown(p) for p in files)) if files else "; no earlier status file found for this job/board"
	if compact:
		earlier = "; earlier status files: " + ", ".join(status_files.shown(p) for p in files) if files else ""
	b = re.sub(r"(?m)^(   Then read: .*)$", lambda mm: mm.group(1).rstrip().rstrip(".") + earlier + ".", b, count=1)
	board_line = home.tooling("install_board_line", key) if board else None
	if board_line:
		b = re.sub(r"(?m)^5\. INSTALL:.*$", lambda mm: board_line.format(board=board, job=job), b, count=1)
	pitfalls = home.CONFIG.get("tooling", {}).get("pitfalls", []) if compact else home.TOOLING.get("pitfalls", [])
	pit = [] if repo else list(pitfalls) + signals.lines("pitfalls", job, model, None if compact else board, prefix=False)
	if key != "home":
		pit = list(home.PROJECTS.rows[key].get("pitfalls", []))
	if pit:
		b = b.rstrip("\n") + "\n\n   PITFALLS (filled by master.py brief):\n" + "\n".join("   - " + p for p in pit) + "\n"
	if LOW_INSTRUCTIONS:
		b = b.rstrip("\n") + "\n\n   LOW-RESERVE INSTRUCTIONS (follow them):\n" + "\n".join("   - " + n for n in LOW_INSTRUCTIONS) + "\n"
	if key != "home":
		b = home.PROJECTS.instructions(key) + b
	left = sorted(set(re.findall(r"<[^<>\n]{2,60}>", b)))
	if compact:
		b = b.replace("<task details>", _text_brief_tasks(ledger, tasks, label), 1)
		left.remove("<task details>")
	from smk.agents import agent_context
	if for_master(agent_context, _submod).is_review(kind):
		b = review_run.with_line(b)
	if a.search_tasks and not a.register_only:
		b += _earlier_orders(key, tasks, ledger)
	a.text, a.left, a.limit = b, left, limit


def _brief_write(a):
	"""Write or print the skeleton; return the path it was written to (or None)."""
	b, board, job, left, model, register_only, write = a.text, a.board, a.job, a.left, a.model, a.register_only, a.write
	# write the skeleton to the briefs dir so the master only edits sections 1-4 in place; an existing brief is never overwritten
	bdir = status_files.briefs_folder(a.key)
	bpath = os.path.join(bdir, job + ".md")
	wpath = None
	if register_only:	# 10.10.0: register the job, no template output
		print(f"# master.py brief: registering {job} only (no brief written; placeholders in the template: {len(left)})")
	elif write:	# 10.10.0: --write FILE: the filled template goes to FILE; an existing file is never overwritten
		wpath = os.path.abspath(os.path.expanduser(write))
		os.makedirs(os.path.dirname(wpath), exist_ok=True)
		try:
			with open(wpath, "x", encoding="utf-8") as f:
				f.write(b + "\n")
		except FileExistsError:
			raise KitError(f"--write {write}: file exists, not overwritten")
		print(f"# master.py brief: skeleton written to {write}; placeholders left: {len(left)}")
	elif not home.tooling("brief_write", a.key):	# 10.0.0: tooling.brief_write false = print only (the master saves/edits it)
		print(b)
		print(f"\n# master.py brief: {home.msg('brief_fill', a.key)}; placeholders left: {len(left)}", file=sys.stderr)
	else:
		os.makedirs(bdir, exist_ok=True)
		try:
			with open(bpath, "x", encoding="utf-8") as f:
				f.write(b + "\n")
		except FileExistsError:
			print(b)
			print(f"\n# master.py brief: {status_files.shown(bpath)} already exists: NOT overwritten (skeleton printed above)", file=sys.stderr)
		else:
			wpath = bpath
			print(f"# master.py brief: skeleton written to {status_files.shown(bpath)}")
			signals.emit("brief_written", job=job, model=model, board=board or "", placeholders=len(left), brief_path=bpath)	# 10.1.0
		print(f"# master.py brief: {home.msg('brief_fill', a.key)} in that file; "
		      f"placeholders left: {len(left)} (`master.py brief-check {job}` before starting the agent)", file=sys.stderr)
	a.wpath = wpath


def _brief_register(a):
	"""Register the agent in the process registry."""
	b, effort, job, kind, kinds, limit, model, owner, prior_statuses, provider, register, tasks, wdir, wpath = a.text, a.effort, a.job, a.kind, a.kinds, a.limit, a.model, a.owner, a.prior_statuses, a.provider, a.register, a.tasks, a.wdir, a.wpath
	if not register:
		return
	# 9.3.0 (kit gap 1): register the agent now, so a forgotten agent-add cannot hide it (the Agent-tool hook later merges into this
	# entry through the same status file)
	r_named, r_any = status_files.status_res()
	sm = r_named.search(b) or r_any.search(b)
	status = sm.group(1) if sm else status_files.default_status(job, a.key)
	owner = owner or (master_lock.read_lock() or {}).get("name") or "master"
	overview.load_warnings(skip_agent=job)
	try:
		registry.agent_add(owner, job, f"brief {job} (registered by master.py brief, model {model})", status, quiet=True, tasks=tasks, work_dir=wdir,
		          job_kind=kinds[0] if kinds else kind, provider=provider, model=model, effort=effort,
		          brief_path=wpath, context_limit=limit, continues=prior_statuses,
		          reservation=a.reservation.get("run_id"), reasons=a.reasons, length=getattr(a, "registered_length", None))
		print(f"# master.py brief: registered agent {job} (owner {owner}, status file {status}"
		      + (", tasks " + ",".join("T%d" % n for n in tasks) if tasks else "") + f"); `agent-done {job}` when it finishes", file=sys.stderr)
	except KitError:
		raise
	except Exception as ex:
		if a.register_only:	# the registration is all this command does
			raise KitError(f"brief {job}: not registered ({ex})") from ex
		print(f"# master.py brief: could not register {job} ({ex}): run agent-add by hand", file=sys.stderr)


def brief(job, model=None, board=None, owner=None, register=True, continues=None, tasks=None, provider=None, reason=None, repo=None, register_only=False, write=None, work_dir=None, no_work_dir=False, kind=None, effort=None, context_limit=None, copy=None, retry=None, length=None, context_reason=None):
	"""Create the brief skeleton for the sub-agent `job` from the brief template and, with `register`, register the agent.

	The model tier is resolved for the target provider; top and deep tiers require `reason` and linked `tasks`, which are
	recorded in the ledger. The template is filled with the job name, date, model, earlier status files (`continues` first),
	configured pitfalls and, for another project (`repo`), its paths. The skeleton is written to the briefs directory (an existing
	brief is printed, not overwritten) and the agent is added to the process registry.
	With `register_only` nothing is written or printed except one line; with `write` (a file path) the skeleton goes to that file
	(refused when it exists) instead of the briefs directory. With `kind` (`code` or `code,test`) the rules line names
	`master.py rules --kind` instead of the whole hard-rules file. A registered brief takes its job number from an open task,
	allocating a task for a new label when no number was given.
	"""
	a = types.SimpleNamespace(job=job, model=model, board=board, owner=owner, register=register, continues=continues, tasks=tasks,
	                        provider=provider, reason=reason, repo=repo, register_only=register_only, write=write,
	                        work_dir=work_dir, no_work_dir=no_work_dir, kind=kind, effort=effort, context_limit=context_limit,
	                        copy=copy, retry=retry, length=length, context_reason=context_reason)
	if length:
		_length(length, kind)	# refuse before anything is written
	a.search_tasks = bool(tasks)
	_brief_parse(a)
	_brief_decide(a)
	categories = registry.task_categories(a.tasks) if a.tasks and not kind else []
	# the kinds of all its tasks: one long or unknown among them makes a long job
	known = kind or (",".join(dict.fromkeys(c or "unknown" for c in categories)) if any(categories) else None)
	a.length, a.length_why = _length(length, known)
	a.registered_length = a.length if length or known else None	# an unknown one stays open for agent-run --kind
	_brief_fill(a)
	_brief_write(a)
	_brief_register(a)
	if not a.register_only:
		_brief_launch_hint(a.provider, a.length, a.length_why)


def _brief_check_warnings(text):
	"""Warn about missing copies and Git commands the agent guard rejects."""
	for match in BRIEF_COPY_LINE.finditer(text):
		path = match[1].strip().strip("`\"'")
		if path and path != "none" and not path.startswith("none (") and not os.path.isdir(os.path.join(home.REPO, os.path.expanduser(path))):
			print(f"warning: brief copy folder does not exist: {path}", file=sys.stderr)
	guard = _submod("git_guard")
	prohibited = re.compile(r"\b(?:never|do not|don't|must not|avoid|blocked|forbidden|prohibited)\b", re.I)
	command = re.compile(r"(?:^\s*(?:(?:[-*+$>]|\d+[.)])\s+)?|`|\b(?i:run|use|execute|then)\s+)(git(?:\.exe)?\s+[^`]+)")
	for n, line in enumerate(text.splitlines(), 1):
		for segment in re.split(r"&&|\|\||;\s+", line):
			for cmd in command.finditer(segment):
				if prohibited.search(segment[:cmd.start(1)]):
					continue
				try:
					args = PC.split_command(cmd[1])
				except ValueError:
					continue
				if not guard.allowed(args[1:]):
					print(f"warning: brief line {n} asks for Git blocked for agents: {cmd[1].strip()}", file=sys.stderr)


def _brief_file(job, entry):
	"""The brief of JOB, for a missing one its place in the project of ENTRY (the home when that project is no longer registered)."""
	key = status_files.entry_key(entry) if entry else None
	folders = dict(status_files.briefs_dirs())
	return status_files.find_brief(job, key) or os.path.join(folders.get(key) or folders["home"], job + ".md")


def brief_check(job, path=None):
	"""Read the selected brief and exit 1 if it is missing or still has template placeholders."""
	workdirs.check_job_name(job)
	from smk.agents import agent_messages
	entry = for_master(agent_messages, _submod)._entry(job) or {}
	bpath = os.path.abspath(os.path.expanduser(path)) if path else entry.get("brief_path") or _brief_file(job, entry)
	try:
		with open(bpath, encoding="utf-8-sig") as f:
			text = f.read()
	except (OSError, UnicodeError) as ex:
		raise KitError(f"cannot read brief {status_files.shown(bpath)} ({ex}): run `master.py brief {job}` first or use --file FILE")
	_brief_check_warnings(text)
	# T80: only the skeleton's own tokens count (an email in angle brackets in a trailer line is not a placeholder)
	try:
		with open(_template_path(entry.get("project_id") or "home"), encoding="utf-8") as f:
			tpl = re.search(r"(?s)```\n(.*?)\n```", f.read())
		own = set(re.findall(r"<[^<>\n]{2,60}>", tpl[1] + TEXT_BRIEF + CONTINUE_BRIEF)) | {"<job>", "<yyyymmdd>"} if tpl else None
	except (OSError, UnicodeError):
		own = None
	left = sorted(t for t in set(re.findall(r"<[^<>\n]{2,60}>", text)) if own is None or t in own)
	if left:
		print(f"{status_files.shown(bpath)}: {len(left)} placeholder(s) left: " + ", ".join(left[:10]))
		raise KitError(code=1)
	return bpath, text, entry


def _launch_kinds(text):
	"""The kinds a ready brief names, else None: a `rules --kind` command, with or without --project, or the kit's job line."""
	found = re.search(r"""master\.py["']?[ \t]+rules\b[^\n`]*?--kind[ \t]+([\w-]+(?:,[\w-]+)*)""", text) or re.search(
		r"(?i)(?:hard rules|rules areas?)[^\n()]*\(kinds: ([\w-]+(?:, ?[\w-]+)*)\)", text)
	return found[1].replace(" ", "") if found else None


def brief_launch(job, path=None, provider=None, length=None):
	"""Check a ready brief, register its agent, and print the local launch hook's accepted Agent input as JSON."""
	bpath, text, entry = brief_check(job, path)
	_, tasks = _brief_tasks(job, entry.get("tasks"))
	kinds = _launch_kinds(text)
	from smk.agents import agent_context
	review = "review" if any(for_master(agent_context, _submod).is_review(k) for k in (kinds, entry.get("job_kind"))) else None
	provider = provider or entry.get("provider")
	if review and not provider and reviewers.reviewers() is not None:
		provider = reviewers.pick(strict=False)
	provider = _brief_provider(provider, tasks)
	from smk.agents import prompt_order
	refusal, hint = prompt_order.check(text, job)
	if refusal:
		raise KitError("brief-launch: " + refusal)
	if hint:
		print("# brief-launch: " + hint, file=sys.stderr)
	line = BRIEF_MODEL_LINE.search(text)
	status = status_files.status_res()[0].search(text)
	if not line or not status:
		raise KitError("brief-launch: the brief needs a MODEL line and a Status file line")
	requested, _, reason = line[1].strip().partition(" (reason: ")
	reason = reason[:-1] if reason.endswith(")") else reason
	hint = BRIEF_EFFORT_LINE.match(text, line.end() + 1)
	try:
		reviewers.check(review, provider, requested)
	except ValueError as exc:
		raise KitError("brief-launch: " + str(exc))
	reviewers.name_warning(job, review or kinds or entry.get("job_kind"))
	model, _, effort = _brief_model(job, requested, provider, reason, tasks, False, hint[1] if hint else None)
	text, limit = _brief_run_context(text, provider, model, entry.get("context_limit"))
	from smk.agents import hard_rules
	rules = for_master(hard_rules, _submod)
	text = rules.launch_line(text, entry.get("project_id") or "home", None, rules.task_texts(tasks)) + text
	if not limit and P.safe_int(os.environ.get("CONTEXT_CAP_TOKENS"), 0) <= 0:
		need, need_tier, _ = P.requires_context_limit(provider, model, P.saved_settings(home.STATE, home.CONFIG), home.CONFIG)
		if need:
			raise KitError("brief-launch: " + P.context_limit_missing(provider, model, need_tier) + " (write the brief again with it)")
	if entry.get("length") and not length:
		size, why = entry["length"], "registered for this job"
	else:
		size, why = _length(length, kinds or entry.get("job_kind"))
	# the launcher and a continuation read it from the entry; an unknown kind stays open for agent-run --kind
	saved_length = size if length or kinds or entry.get("job_kind") or entry.get("length") else None
	tiers = P.model_tiers(home.CONFIG, P.saved_settings(home.STATE, home.CONFIG))
	from smk.usage import context_tuning
	tier = for_master(context_tuning, _submod).model_tier(model, provider, tiers)
	description = " ".join([*(f"T{n}" for n in tasks), job])
	inp = dict(subagent_type="general-purpose", description=description, prompt=text, model=model)
	if effort and provider == "claude":
		inp["effort"] = effort
	try:
		result = subprocess.run([sys.executable, "-I", os.path.join(home.KIT_DIR, "agent-brief-hook.py")], cwd=home.REPO, timeout=30,
		                        input=json.dumps(dict(tool_name="Agent", hook_event_name="PreToolUse", tool_input=inp)),
		                        env=dict(os.environ, SESSION_MASTER_PROVIDER=provider), capture_output=True, **PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		raise KitError(f"brief-launch: launch hook could not run ({PC.subprocess_error(ex)})")
	if result.returncode:
		raise KitError((result.stderr or result.stdout).strip() or f"brief-launch: launch hook exited {result.returncode}")
	registered = (entry.get("provider"), entry.get("brief_model"), entry.get("brief_effort"), entry.get("status"), entry.get("brief_path"))
	if registered != (provider, model, effort, status[1], bpath) or limit != (entry.get("context_limit") or {}) or saved_length not in (None, entry.get("length")) or (
		entry.get("done") or entry.get("archived") or status_files.status_final(status[1])
	):
		reasons = []
		_brief_model(job, requested, provider, reason, tasks, True, effort, reasons=reasons)
		work = re.search(r"(?m)^[ \t]*(?:6\. ENV: |5\. )?WORK DIR:? ([^\n]+?)(?: \(full job name;[^\n]*)?$", text)
		owner = entry.get("owner") or (master_lock.read_lock() or {}).get("name") or "master"
		registry.agent_add(owner, job, f"brief-launch {description}", status[1], quiet=True, tasks=tasks, brief_path=bpath,
		          work_dir=work[1].strip() if work and work[1].strip() != "none" else None,
		          job_kind=kinds.split(",")[0] if kinds else None, reasons=reasons, provider=provider, model=model, effort=effort, context_limit=limit, length=saved_length)
	result = dict(job=job, brief=bpath, provider=provider, tier=tier, effort=effort, length=size, length_reason=why, tool_input=inp)
	preference = _launch_preference(provider, size)
	if preference:
		result["launch_preference"] = preference
	print(json.dumps(result, indent=2))
