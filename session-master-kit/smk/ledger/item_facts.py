"""Facts derived from the events of tasks and questions: category, outcome, rework, spend, provenance, progress states."""
import re
import time
from smk.ledger import host
from smk.ledger import entries
from smk.ledger import format
from smk.ledger import store


def progress_states(include_terminal=False, blocked_notes=None):
	"""Read non-idle progress states, optionally including terminal states and collecting blocker notes."""
	from smk.ledger import progress
	rows = progress.rows()
	plugin = host.progress_plugin()
	if callable(getattr(plugin, "current_progress", None)):
		rows = plugin.current_progress(rows, host.submod("ledger").M)
	states = {}
	resumes = None
	for row in rows:
		tid, state = row["task_id"], row["state"]
		if state == "blocked":
			note = " ".join((row.get("note") or "").split())
			if not row.get("origin") and note.lower().startswith("paused"):
				if resumes is None:
					resumes = {e["id"]: format._epoch(e.get("ts")) or 0 for e in store.ledger_events(False)
					           if e["kind"] == "t" and e.get("event") == "resume"}
				if resumes.get(tid, -1) >= (row.get("updated_at") or 0):
					continue
			if blocked_notes is not None:
				blocked_notes[tid] = note or "No reason recorded"
		if state in ("in_progress", "review", "blocked") or (include_terminal and state in ("done", "failed")):
			states[tid] = state
	return states


def _asks_author(ev):
	"""A fresh master prompt, including a reply that explicitly asks for a decision."""
	return bool(ev.get("text") and (ev["event"] == "reopen" or (ev["event"] == "reply" and ev.get("ask"))))


def plain_approvals(events):
	"""Numbers of the approvals whose current prompt is a plain one: after a follow-up of the user the master asked without new pictures."""
	talked, plain = set(), set()	# TALKED: a follow-up and no picture since
	for ev in events:
		if ev.get("kind") != "q" or not str(ev.get("id")).isdigit():
			continue
		n = int(ev["id"])
		if ev.get("event") == "followup":
			talked.add(n)
		if ev.get("pictures"):
			talked.discard(n)
		if _asks_author(ev):
			if n in talked:
				plain.add(n)
			else:
				plain.discard(n)
	return plain


def task_facts(events, now=None):
	"""{task number: dict} of the optional task fields: project, category, outcome (+ by/of), rework [reasons], spend {provider: [usd, requests,
	redos]}, waits (closed seconds per reason), waiting (open reasons), links (Q ids, demos, reviews), size [files, plus, minus, assets],
	checks [run, passed, failed, recheck, count], questions (Q ids with task/blocks = N), kit, batch."""
	out = {}
	projects = host.up("PROJECTS")	# once: the lookup through the host is too slow for every event

	def get(n):
		"""The fields of task N, made at its first event."""
		f = out.get(n)
		if f is None:
			f = out[n] = {"rework": [], "spend": {}, "waits": {}, "open_waits": {}, "q": [], "demos": [], "reviews": [],
			              "size": [0, 0, 0, 0], "sized": False, "checks": None, "nchecks": 0}
		return f

	for ev in events:
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		if ev.get("kind") == "q" and e == "add":
			for t in list(ev.get("blocks") or []) + entries.task_ids(ev.get("task")):
				try:
					f = get(int(t))
				except Exception:
					continue
				if n not in f["q"]:
					f["q"].append(n)
			continue
		if ev.get("kind") != "t":
			continue
		f = get(n)
		if projects:
			f["project_id"] = ev.get("project_id", "home")
		if e in ("add", "set"):
			keys = ("category", "project", "kit", "batch") if e == "add" else ("category", "project")
			for k in keys:
				if ev.get(k):
					f[k] = ev[k]
			if "topic" in ev:
				f["topic"] = ev["topic"]
			if e == "add":	# a task added with the question it comes from
				f["q"].extend(q for q in ev.get("q") or () if q not in f["q"])
			if ev.get("only_provider"):	# a task bound to one provider; the value "none" clears the binding
				if ev["only_provider"] == "none":
					f.pop("only_provider", None)
				else:
					f["only_provider"] = ev["only_provider"]
		elif e == "done":
			for k in ("outcome", "superseded_by", "duplicate_of"):
				f.pop(k, None)
				if ev.get(k):
					f[k] = ev[k]
		elif e in ("reopen", "rework") and (ev.get("reason") or e == "rework"):
			f["rework"].append(ev.get("reason") or "other")
		elif e == "spend":
			p = f["spend"].setdefault(ev.get("provider") or "?", [0.0, 0, 0])
			p[0] += format._num(ev.get("usd"))
			p[1] += int(format._num(ev.get("requests")))
			p[2] += int(format._num(ev.get("redos")))
		elif e == "wait":
			r, t = ev.get("reason") or "other", format._epoch(ev.get("ts"))
			if ev.get("action") == "start":
				f["open_waits"].setdefault(r, t)
			elif ev.get("action") == "end" and r in f["open_waits"]:
				t0 = f["open_waits"].pop(r)
				if t0 is not None and t is not None:
					f["waits"][r] = f["waits"].get(r, 0) + max(int(t - t0), 0)
		elif e == "link":
			for k, key in (("q", "q"), ("demo", "demos"), ("review", "reviews")):
				for v in (ev.get(k) if isinstance(ev.get(k), list) else [ev.get(k)] if ev.get(k) else []):
					if v not in f[key]:
						f[key].append(v)
		elif e == "size":
			for i, k in enumerate(("files", "plus", "minus", "assets")):
				f["size"][i] += int(format._num(ev.get(k)))
			f["sized"] = True
		elif e == "check" and ev.get("batch") is None:	# merge-batch attempts carry a batch id and no counts
			f["checks"] = {k: ev.get(k) for k in ("run", "passed", "failed", "recheck") if ev.get(k) is not None}
			f["nchecks"] += 1
	return out


def task_wait_seconds(f, now=None):
	"""Closed waits + open waits counted up to NOW."""
	s = sum(f["waits"].values())
	for t0 in f["open_waits"].values():
		if t0 is not None:
			s += max(int((now or time.time()) - t0), 0)
	return s


def task_facts_text(f):
	"""'category code; outcome failed; rework 2 (markup, bug); spend $1.20 (openai $1.20, 3 req, 1 redo); wait 3h (question 3h);
	waiting: demo; links Q12, demo 204, review PATH; size 5 files +120/-30, 2 assets; checks 19 run, 19 passed, 0 failed, recheck yes'
	('' when the task has none of them)."""
	p = []
	if f.get("category"):
		p.append("category " + f["category"])
	if f.get("outcome"):
		p.append("outcome " + f["outcome"] + (f" by T{f['superseded_by']}" if f.get("superseded_by") else "")
		         + (f" of T{f['duplicate_of']}" if f.get("duplicate_of") else ""))
	if f["rework"]:
		p.append(f"rework {len(f['rework'])} ({', '.join(f['rework'])})")
	if f["spend"]:
		tot = sum(v[0] for v in f["spend"].values())
		p.append(f"spend ${tot:,.2f} (" + "; ".join(f"{k} ${v[0]:,.2f}" + (f", {v[1]} req" if v[1] else "") + (f", {v[2]} redo{'s' if v[2] != 1 else ''}" if v[2] else "")
		                                     for k, v in sorted(f["spend"].items())) + ")")
	if f["waits"]:
		p.append(f"wait {format.fmt_dur(sum(f['waits'].values()))} (" + ", ".join(f"{r} {format.fmt_dur(s)}" for r, s in sorted(f["waits"].items())) + ")")
	if f["open_waits"]:
		p.append("waiting: " + ", ".join(sorted(f["open_waits"])))
	links = [f"Q{q}" for q in f["q"]] + [f"demo {d}" for d in f["demos"]] + [f"review {r}" for r in f["reviews"]]
	if links:
		p.append("links " + ", ".join(links))
	if f["sized"]:
		fl, pl, mi, a = f["size"]
		p.append(f"size {fl} file{'s' if fl != 1 else ''} +{pl}/-{mi}" + (f", {a} asset{'s' if a != 1 else ''}" if a else ""))
	if f["checks"] is not None:
		c = f["checks"]
		p.append("checks " + ", ".join(f"{c[k]} {k}" for k in ("run", "passed", "failed") if k in c) + (f", recheck {c['recheck']}" if "recheck" in c else "")
		         + (f" ({f['nchecks']} check runs)" if f["nchecks"] > 1 else ""))
	return "; ".join(p)


Q_PROV_FIELDS = ("source", "session_name", "agent", "model", "task", "category", "blocks")


def q_facts(events):
	"""{question number: dict}: prov (explicit provenance fields of the add event), shown (True when a provenance flag was given),
	reasks [reasons of q-asked repeats], asks (count), answer_type, cost [tokens, usd], rules [docs], asked_at, answered_at, batch, kit."""
	out = {}
	for ev in events:
		if ev.get("kind") != "q" or ev.get("event") in ("bookmark", "read", "script", "script_result"):
			continue
		try:
			n, e = int(ev["id"]), ev["event"]
		except Exception:
			continue
		f = out.setdefault(n, {"prov": {}, "shown": False, "reasks": [], "asks": 0, "cost": [0, 0.0], "costed": False, "rules": []})
		if e == "add":
			f["prov"] = {k: ev[k] for k in Q_PROV_FIELDS if ev.get(k)}
			f["shown"] = bool(ev.get("prov_flags"))
			for k in ("asked_at", "batch", "kit"):
				if ev.get(k):
					f[k] = ev[k]
		elif e == "asked":
			f["asks"] += 1
			f["asked_at"] = ev.get("asked_at") or f.get("asked_at")
			if ev.get("reason"):
				f["reasks"].append(ev["reason"])
		elif e in ("answer", "superseded"):
			f["answer_type"] = ev.get("answer_type") or ("superseded" if e == "superseded" else None)
			f["answered_at"] = ev.get("answered_at") or (ev.get("ts") if not ev.get("imported") else None)
		elif e == "reopen" or _asks_author(ev):
			f.pop("answer_type", None)
			f.pop("answered_at", None)
		elif e == "cost":
			f["cost"][0] += int(format._num(ev.get("tokens")))
			f["cost"][1] += format._num(ev.get("usd"))
			f["costed"] = True
		elif e == "rule" and ev.get("doc"):
			f["rules"].append(ev["doc"])
	return out


def q_provenance(events):
	"""One line of the provenance of a question (all fields, auto ones too) for q-history; '' when nothing is recorded."""
	f = next(iter(q_facts(events).values()), None)
	if not f:
		return ""
	p = [f"{k} {','.join('T%s' % x for x in v) if k == 'blocks' else (entries.tasks_text(v) if k == 'task' else v)}" for k, v in f["prov"].items()]
	for k in ("asked_at", "answered_at", "answer_type", "batch", "kit"):
		if f.get(k):
			p.append(f"{k} {f[k]}")
	return "; ".join(p)


def q_created_text(f):
	"""Return the `- Created:` text of a question (its explicit provenance fields, several tasks as `task T1, T2`); '' without provenance flags."""
	if not f["shown"]:
		return ""
	pv = f["prov"]
	p = [f"{k.replace('session_name', 'session')} " + (",".join("T%s" % x for x in v) if k == "blocks" else (entries.tasks_text(v) if k == "task" else str(v)))
	     for k, v in pv.items()]
	return "; ".join(p)


def q_facts_text(f):
	"""Return the one-line text of a question's facts F (re-asks, preparation cost, outcome)."""
	p = []
	if f["reasks"]:
		p.append(f"re-asked {len(f['reasks'])} (" + ", ".join(f["reasks"]) + ")")
	if f["costed"]:
		p.append("prep " + ", ".join(([format.fmt_tokens(f["cost"][0]) + " tokens"] if f["cost"][0] else []) + ([f"${f['cost'][1]:,.2f}"] if f["cost"][1] else [])) )
	if f["rules"]:
		p.append("rule " + ", ".join(f["rules"]))
	return "; ".join(p)


def _insert_after_status(b, lines):
	"""Insert LINES right after the '- Status:' line of block B (at the end when it has none)."""
	if not lines:
		return b
	add = "\n".join(lines)
	nb = re.sub(r"(?m)^(- Status: .*)$", lambda m: m.group(1) + "\n" + add, b, count=1)
	return nb if nb != b else b.rstrip("\n") + "\n" + add + "\n"
