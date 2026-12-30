#!/usr/bin/env python3
"""Reporting & token analytics for session-master-kit (lazy-loaded by master.py)."""
import functools
import json
import os
import time

from smk.ledger import access
from smk.base import reuse
from smk.base import signals
from smk.base.errors import KitError
from smk.base import timefmt
from smk.base import platform_compat as PC

open = PC.text_open  # text files are UTF-8 on every OS (plain open() off Windows)

M = globals().get("M")


def bind(master_mod):
	"""Bind the loaded master module as M (the shared namespace of the reporting functions)."""
	global M
	M = master_mod


def unassigned_line(rows):
	"""'unassigned agents: N of M (X% of the agent tokens)' for the token-ledger ROWS without a task link."""
	unl = [r for r in rows if not r.get("tasks")]
	tot = sum(r.get("tokens", 0) for r in rows)
	pct = sum(r.get("tokens", 0) for r in unl) * 100.0 / tot if tot else 0.0
	return f"unassigned agents: {len(unl)} of {len(rows)} ({pct:.0f}% of the agent tokens); link one later with `master.py agent-done AGENT --task N`"


def token_totals_lines(lo=None, hi=None, project_id=None):
	"""Lines that explain the token totals of the window [LO, HI) for PROJECT_ID: measured, estimated, unassigned and the dropped duplicates.
	The numbers come from the function the dashboard uses (dashboard_metrics.token_totals), with the same project and time filters."""
	stats = _jsonl(os.path.join(M.STATE_DIR, "session-stats.jsonl"))
	return signals.token_totals_lines(stats, _jsonl(M.LEDGER), project_id, lo, hi)


def tokens_report(days=None, project_id=None):
	"""Token ledger: total per kind and per model, and the 10 biggest agents."""
	rows = _jsonl(M.LEDGER)
	if project_id:
		rows = [r for r in rows if r.get("project_id", "home") == project_id]
	cut = None
	if days:
		cut = timefmt.format_local(time.time() - float(days) * 86400)
		rows = [r for r in rows if r.get("time", "") >= cut]
	task_rows = M.task_token_rows(cut, project_id=project_id)	# 10.2.0: per-task section from the tasks ledger
	if not rows and not task_rows:
		print("token ledger empty (master.py agent-done AGENT --tokens N [--model M] [--kind K])")
		return
	if task_rows:
		print("by task:")
		for line in M.task_token_lines(task_rows, 10 ** 6):
			print("  " + line)
		unl = [r for r in rows if not r.get("tasks")]
		print(f"  on tasks: {sum(t for _, t, _, _ in task_rows):,}; unlinked agents: {len(unl)} ({sum(r.get('tokens', 0) for r in unl):,} tokens)")
	if rows:
		print(unassigned_line(rows))
	for line in token_totals_lines(time.time() - float(days) * 86400 if days else None, None, project_id):
		print(line)
	if not rows:
		return
	for key in (("project_id", "kind", "model") if M.PROJECTS else ("kind", "model")):
		agg = {}
		for r in rows:
			a = agg.setdefault(r.get(key, "home" if key == "project_id" else "?"), [0, 0])
			a[0] += 1; a[1] += r.get("tokens", 0)
		print(f"by {key}:")
		for k, (n, t) in sorted(agg.items(), key=lambda kv: -kv[1][1]):
			print(f"  {k:24s} agents={n:3d} tokens={t:>12,} avg={t // n:>10,}")
	print("biggest:")
	for r in sorted(rows, key=lambda r: -r.get("tokens", 0))[:10]:
		print(f"  {r.get('tokens', 0):>10,}  {r.get('agent')}  ({r.get('kind')}, {r.get('model')}, {r.get('time')})")
	print(f"TOTAL agents={len(rows)} tokens={sum(r.get('tokens', 0) for r in rows):,}")


# ---- report (10.2.0) ----
# `report [--days D] [--by SECTION] [--metric tokens|time|usd] [--top N] [--md]`: what consumes tokens / time / spend. Sources: the
# agent runs of the tasks ledger (agents, kind, model, seconds), the tasks/questions ledger (task tokens/time/spend/waits/rework,
# question provenance and answer types) and the stats ledger (session-stats.jsonl: per transcript tools, activities, targets with
# cost weight = result tokens x later requests, and tool-call seconds). With --days D every table compares with the D days before.
REPORT_SECTIONS = ("task", "category", "kind", "model", "provider", "kit", "activity", "tool", "file", "questions", "estimates")


_utc_epoch = timefmt.parse_utc


def _jsonl(path, copy=True):
	"""Use durable run records for agent totals, and local JSONL for telemetry. COPY False: the kept rows themselves, only for reading."""
	if path == M.LEDGER:
		return M.agent_runs()
	try:
		rows = reuse.jsonl_rows(path) if reuse.active() else PC.state_files().iter_rows(path)
		return [dict(row) for row in rows] if copy else list(rows)
	except OSError:
		return []


jsonl = _jsonl
utc_epoch = _utc_epoch


INFER_HINTS = {"dashboard": "ui", "search": "code", "index": "code", "hook": "code", "plugin": "code", "loop": "code", "port": "code",
               "tests": "test", "audit": "test", "handover": "ops", "session": "ops", "install": "ops"}


def infer_category(names, title=""):
	"""Task category guessed from agent job names / status texts NAMES (preferred) and the TITLE: whole words are matched against the task
	categories, the kind aliases and config `task_category_hints` (word -> category); None when no word matches."""
	hints = dict(INFER_HINTS, **(M.CONFIG.get("task_category_hints") or {}))
	cats = set(M.T_CATEGORIES)

	def word_cat(text):
		"""Return the categories of the words of TEXT, in order."""
		out = []
		for w in "".join(ch if ch.isalnum() else " " for ch in str(text).lower()).split():
			for cand in (w, w[:-1] if w.endswith("s") else w):
				c = cand if cand in cats else (hints.get(cand) or M.KIND_ALIASES.get(cand))
				if c:
					out.append(c)
					break
		return out
	for text in list(names) + [title]:
		cs = word_cat(text)
		if cs:
			return max(cs, key=cs.count)
	return None


def normalise_models(by_model):
	"""Merge the model rows of BY_MODEL ({label: value} per metric): `<synthetic>` placeholders are dropped, a bare family alias
	(`opus`) joins the exact id of that family (`claude-opus-5-5`) found in the data, a `(sessions)` suffix is kept."""
	synth = M.P.synthetic_models()
	full = {}
	for k, v in by_model.items():
		base = k.replace(" (sessions)", "")
		fam = M.P.model_family(base)
		if fam and base != fam and base not in synth and (fam not in full or v > by_model.get(full[fam], 0)):
			full[fam] = k
	out = {}
	for k, v in by_model.items():
		base, suf = (k[:-len(" (sessions)")], " (sessions)") if k.endswith(" (sessions)") else (k, "")
		if base in synth:
			continue
		if base in M.P.MODEL_FAMILIES and base in full:
			base = full[base].replace(" (sessions)", "")
		out[base + suf] = out.get(base + suf, 0) + v
	return out


MASTER_CLOSED = object()	# decision marker: the question was closed by the master (closure "master"), not answered by the author


def _master_closure(e):
	"""True when the `answer` or `close` event E of a question carries the closure marker "master"; unmarked (older) events stay unknown."""
	return e.get("event") in ("answer", "close") and str(e.get("closure") or "").lower() == "master"


def _master_close(e):
	"""True for a `close` event of a question that the master closed (a `close` without the marker is not counted as a closure)."""
	return e.get("event") == "close" and _master_closure(e)


def report_data(lo, hi, overlap=False, events=None, stats_rows=None, own=None, providers_only=False):
	"""All report numbers of the window [lo, hi) (epoch seconds) as {section: {metric: {label: value}}} + rates + overview.

	With overlap, count the whole transcript run when it overlaps the window.
	The dashboard can supply task events with reconciled tokens and its current stats rows. OWN collects, per category, the tokens
	of the task events that no run produced.

	PROVIDERS_ONLY, for the two dashboard windows: only the provider section and the counts, tokens, cost and unpriced names of the
	overview are filled; no agent run is read and no target is unpacked."""
	inw = lambda t: t is not None and lo <= t < hi
	num = M._num	# one facade lookup instead of one per number
	evs = events if events is not None else (M.ledger_events(False) if os.path.exists(M.ledger_path()) else [])
	titles = {int(e["id"]): e.get("title", "") for e in evs if e.get("kind") == "t" and e.get("event") == "add" and str(e.get("id")).isdigit()}
	facts = M.task_facts(evs)
	sec = {s: {"tokens": {}, "time": {}, "usd": {}, "count": {}} for s in REPORT_SECTIONS}
	add = lambda s, m, k, v: sec[s][m].__setitem__(k, sec[s][m].get(k, 0) + v) if v else None
	kinds_of = {}
	for e in evs:
		if e.get("kind") == "t" and e.get("event") == "tokens" and e.get("agent_kind"):
			kinds_of.setdefault(int(e["id"]), []).append(e["agent_kind"])

	agents_of, status_of = {}, {}
	for e in evs:
		if e.get("kind") != "t":
			continue
		try:
			n = int(e["id"])
		except Exception:
			continue
		if e.get("event") == "tokens" and e.get("agent"):
			agents_of.setdefault(n, []).append(str(e["agent"]))
		elif e.get("event") == "status" and e.get("text"):
			status_of.setdefault(n, []).append(str(e["text"])[:120])

	@functools.cache	# its inputs do not change during one report; asked twice per token event
	def cat(n):
		"""Category of task N: its recorded category, else the most common of its token kinds, else inferred from the agent job names,
		the "doing: JOB" status texts and the title (infer_category), else uncategorized."""
		c = (facts.get(n) or {}).get("category")
		if c:
			return c
		cs = [M.kind_category(k) for k in kinds_of.get(n, [])]
		cs = [c for c in cs if c]
		if cs:
			return max(dict.fromkeys(cs), key=cs.count)	# break ties in ledger order
		return infer_category(agents_of.get(n, []) + [x for x in status_of.get(n, []) if x.lower().startswith("doing")], titles.get(n, "")) or "uncategorized"
	label = lambda n: f"T{n} {titles.get(n, '')}".strip()
	for e in evs:
		t = timefmt.parse_local(e.get("ts"))
		if e.get("kind") != "t" or not inw(t):
			continue
		try:
			n = int(e["id"])
		except Exception:
			continue
		if e.get("event") == "tokens":
			for m, v in (("tokens", int(num(e.get("tokens")))), ("time", int(num(e.get("seconds"))))):
				add("task", m, label(n), v)
				add("category", m, cat(n), v)
				add("kit", m, e.get("kit") or "before 10.2.0", v)
			if own is not None and not e.get("_run_source") and int(num(e.get("tokens"))) > 0:
				own[cat(n)] = own.get(cat(n), 0) + int(num(e.get("tokens")))
			est = e.get("_run_usd")	# dashboard transcript or native message cost, including cache and output
			names = e.get("_run_unpriced")
			if est is None:
				usage = {"model": e.get("model"), "input": int(num(e.get("tokens"))), "ts": e.get("ts")}
				est = M.P.estimate_usd(usage, M.CONFIG.get("pricing"))
				names = M.P.unpriced(usage, M.CONFIG.get("pricing"))
			M.P.mark_unpriced(sec["task"].setdefault("unpriced", {}), names, label(n))
			M.P.mark_unpriced(sec["category"].setdefault("unpriced", {}), names, cat(n))
			add("task", "usd", label(n), est)
			add("category", "usd", cat(n), est)
		elif e.get("event") == "spend":
			add("task", "usd", label(n), num(e.get("usd")))
			add("category", "usd", cat(n), num(e.get("usd")))
	undated = sum(1 for e in evs if e.get("kind") in ("t", "q") and not e.get("imported") and timefmt.parse_local(e.get("ts")) is None
	              and e.get("event") in ("add", "done", "reopen", "tokens", "spend", "answer", "superseded"))	# records no window can hold
	for r in ([] if providers_only else _jsonl(M.LEDGER)):	# token ledger: agents
		if not inw(timefmt.parse_local(r.get("time"))):
			undated += timefmt.parse_local(r.get("time")) is None
			continue
		for m, v in (("tokens", int(num(r.get("tokens")))), ("time", int(num(r.get("seconds"))))):
			add("kind", m, r.get("kind") or "?", v)
			add("model", m, r.get("model_id") or r.get("model") or "?", v)
		add("kind", "count", r.get("kind") or "?", 1)
		add("model", "count", r.get("model_id") or r.get("model") or "?", 1)
	ov = {"transcripts": 0, "sessions": 0, "agents": 0, "reviews": 0, "requests": 0, "fresh": 0, "cache_read": 0, "base": [], "peak": [], "base_x_req": 0, "in": 0, "rereads": 0, "est_usd": 0.0, "cold_spikes": 0, "cold_tokens": 0, "reread_files": {}, "outputs": {}, "long_agents": []}
	pricing_cfg = M.CONFIG.get("pricing")
	review_models = M.P.review_models()
	if stats_rows is None:
		stats_rows = _jsonl(os.path.join(M.STATE_DIR, "session-stats.jsonl"))
	for r in stats_rows:	# stats ledger: transcripts
		st = _utc_epoch(r.get("start"))
		if not (inw(st) or (overlap and st is not None and st < hi and st + num(r.get("duration_s")) >= lo)):
			continue
		ov["transcripts"] += 1
		is_rev = r.get("kind") == "review" or r.get("model") in review_models	# also rows recorded before T80
		ov["reviews" if is_rev else ("sessions" if r.get("kind") == "session" else "agents")] += 1	# T80: approval reviewers apart
		ov["requests"] += int(num(r.get("requests")))
		fresh_val = int(num(r.get("fresh"))) or int(num(r.get("input")) + num(r.get("cache_creation")) + num(r.get("output")))
		ov["fresh"] += fresh_val
		ov["cache_read"] += int(num(r.get("cache_read")))
		ov["in"] += int(num(r.get("total_in")))
		ov["rereads"] += sum(max(int(num(c)) - 1, 0) for c in (r.get("reread") or {}).values())
		for pth, c in (r.get("reread") or {}).items():	# files read again (count - 1 extra reads)
			ov["reread_files"][pth] = ov["reread_files"].get(pth, 0) + max(int(num(c)) - 1, 0)
		for b in [] if providers_only else reuse.field(r, "targets") or []:	# largest single command / tool outputs
			if b.get("result_tokens"):
				k = f"{b.get('tool')}: {str(b.get('what'))[:70]}"
				ov["outputs"][k] = max(ov["outputs"].get(k, 0), int(num(b.get("result_tokens"))))
		if r.get("peak_context") and r.get("kind") != "session":
			ov["long_agents"].append((int(r["peak_context"]), str(r.get("kind") or "?")[:60], int(num(r.get("duration_s")))))
		ov["cold_spikes"] += int(num(r.get("cold_cache_spikes")))
		ov["cold_tokens"] += int(num(r.get("cold_cache_tokens")))
		row_usd = M.P.estimate_usd(r, pricing_cfg)
		ov["est_usd"] += row_usd
		prov = r.get("provider") or M.P.DEFAULT_PROVIDER
		names = M.P.unpriced(r, pricing_cfg)
		M.P.mark_unpriced(ov, names)
		M.P.mark_unpriced(sec["provider"].setdefault("unpriced", {}), names, prov)
		add("provider", "tokens", prov, fresh_val)
		add("provider", "time", prov, int(num(r.get("duration_s"))))
		add("provider", "usd", prov, row_usd)
		add("provider", "count", prov, 1)
		if providers_only:
			continue
		if r.get("base_context"):
			ov["base"].append(int(r["base_context"]))
			ov["base_x_req"] += int(r["base_context"]) * int(num(r.get("requests")))
		if r.get("peak_context"):
			ov["peak"].append(int(r["peak_context"]))
		if r.get("model") and r.get("kind") == "session":	# sessions are not in the token ledger: their fresh tokens per model
			add("model", "tokens", r["model"] + " (sessions)", int(num(r.get("fresh"))))
		for k, v in (r.get("tools") or {}).items():
			add("tool", "tokens", k, int(num(v.get("cost_weight"))))
			add("tool", "time", k, num(v.get("seconds")))
			add("tool", "count", k, int(num(v.get("calls"))))
		acts = r.get("activities")
		if acts is None:	# rows recorded before 10.2.0: classify by tool name only
			ov["old_rows"] = ov.get("old_rows", 0) + 1
			acts = {}
			for k, v in (r.get("tools") or {}).items():
				a = acts.setdefault(_classify(k, ""), {"cost_weight": 0, "seconds": 0, "calls": 0})
				for f in ("cost_weight", "seconds", "calls"):
					a[f] += num(v.get(f))
		for k, v in acts.items():
			add("activity", "tokens", k, int(num(v.get("cost_weight"))))
			add("activity", "time", k, num(v.get("seconds")))
			add("activity", "count", k, int(num(v.get("calls"))))
		for b in (reuse.field(r, "targets") or [{"tool": b.get("tool"), "what": b.get("what"), "cost_weight": int(num(b.get("tokens"))) * int(num(b.get("later_requests")))}
		                               for b in reuse.field(r, "biggest") or []]):
			k = f"{b.get('tool')}: {str(b.get('what'))[:70]}"
			add("file", "tokens", k, int(num(b.get("cost_weight"))))
			add("file", "time", k, num(b.get("seconds")))
	if providers_only:
		return sec, {}, ov
	# questions: provenance counts, answer types; tasks: rework, waits
	rates = {"closed": 0, "reworked": 0, "rework_events": 0, "answers": 0, "default_ok": 0, "wait": 0, "work": sum(sec["task"]["time"].values()),
	         "q_waits": [], "q_open": 0, "undated": undated, "outcomes": {}, "closed_reopened": 0, "reopened": 0, "reopened_open": 0,
	         "q_asked": 0, "answered": 0, "answers_untyped": 0, "answer_types": {}, "master_closed": 0, "answers_unmarked": 0, "closure_marked": False}
	win_state, reopened, answered_ids, asked_ids = {}, set(), {}, set()	# task -> last state in the window; tasks reopened; question -> (answer type, closure marked); questions asked
	for m in sec["model"]:
		sec["model"][m] = normalise_models(sec["model"][m])
	q_added, q_done, q_master = {}, {}, set()	# question id -> asked / answered epoch, for ALL questions (not only the blocking ones); closed by the master
	for e in evs:
		if e.get("kind") == "q" and not e.get("imported") and str(e.get("id")).isdigit():
			if e.get("event") == "add":
				q_added.setdefault(int(e["id"]), timefmt.parse_local(e.get("ts")))
			elif (e.get("event") == "reopen" or (e.get("event") == "reply" and e.get("ask") and e.get("text"))) and int(e["id"]) in q_added:	# a reply that asks again reopens too
				q_added[int(e["id"])] = timefmt.parse_local(e.get("ts"))
				q_done.pop(int(e["id"]), None)
				q_master.discard(int(e["id"]))
			elif e.get("event") in ("answer", "superseded") or _master_close(e):
				n = int(e["id"])
				if n not in q_done or (n in q_master and not _master_closure(e)):	# the first closure counts; a later answer of the author replaces a master closure
					q_done[n] = timefmt.parse_local(e.get("ts"))
					(q_master.add if _master_closure(e) else q_master.discard)(n)
	for n, t0 in q_added.items():
		if n not in q_done:
			rates["q_open"] += 1
		elif t0 is not None and inw(q_done[n]) and n not in q_master:	# a closure by the master is no answer of the author
			rates["q_waits"].append(max(int(q_done[n] - t0), 0))
	for e in evs:
		t = timefmt.parse_local(e.get("ts"))
		if not inw(t):
			continue
		k, ev = e.get("kind"), e.get("event")
		if k == "t" and ev in ("done", "reopen") and not e.get("imported") and str(e.get("id")).isdigit():	# last state of each task in the window
			win_state[int(e["id"])] = (e.get("outcome") or "done") if ev == "done" else "reopened"
			if ev == "reopen":
				reopened.add(int(e["id"]))
		if k == "q" and ev == "add" and not e.get("imported") and str(e.get("id")) not in asked_ids:	# a repeated record of one question counts once
			asked_ids.add(str(e.get("id")))
			rates["q_asked"] += 1
			add("questions", "count", "all", 1)
			for f in ("task", "agent", "session_name", "model", "source", "category"):
				if f == "task":
					for t in access.current(M._submod).task_ids(e.get(f)):
						add("questions", "count", f"task T{t}", 1)
				elif e.get(f):
					add("questions", "count", f"{f.replace('session_name', 'session')} " + str(e[f]), 1)
			for b in e.get("blocks") or []:
				add("questions", "count", f"blocks T{b}", 1)
		elif k == "q" and (ev in ("answer", "superseded") or _master_close(e)) and not e.get("imported"):
			if e.get("closure"):
				rates["closure_marked"] = True
			if _master_closure(e):	# closed by the master: neither an answer nor a default approval of the author
				answered_ids.setdefault(str(e.get("id")), MASTER_CLOSED)	# never replaces an answer of the author
			else:
				at = e.get("answer_type") or ("superseded" if ev == "superseded" else None)
				answered_ids[str(e.get("id"))] = (at, bool(e.get("closure")))	# one decision per question: a repeated record is not counted twice
		elif k == "t" and ev == "done" and not e.get("imported"):	# distinct tasks closed in the window
			rates.setdefault("closed_ids", set()).add(int(e["id"]))
		elif k == "t" and (ev == "rework" or (ev == "reopen" and e.get("reason"))):
			rates["rework_events"] += 1
	ids = rates.pop("closed_ids", set())
	rates["closed"] = len(ids)
	for n in ids:
		if win_state.get(n) != "reopened":
			rates["outcomes"][win_state.get(n, "done")] = rates["outcomes"].get(win_state.get(n, "done"), 0) + 1
	rates["closed_reopened"] = len(ids) - sum(rates["outcomes"].values())
	rates["reopened"] = len(reopened)
	rates["reopened_open"] = sum(1 for n in reopened if win_state.get(n) == "reopened")
	rates["master_closed"] = sum(1 for v in answered_ids.values() if v is MASTER_CLOSED)
	rates["answered"] = len(answered_ids) - rates["master_closed"]
	for v in answered_ids.values():
		if v is MASTER_CLOSED:
			continue
		at = v[0]
		rates["answers_unmarked"] += not v[1]
		if at:
			rates["answers"] += 1
			rates["default_ok"] += at == "default-ok"
			rates["answer_types"][at] = rates["answer_types"].get(at, 0) + 1
		else:	# a recorded answer without a type stays visible; it is not guessed to be any type
			rates["answers_untyped"] += 1
	rates["reworked"] = sum(1 for n in ids if (facts.get(n) or {}).get("rework"))
	starts = {}	# waits that ended in the window
	for e in evs:
		if e.get("kind") == "t" and e.get("event") == "wait":
			key = (e.get("id"), e.get("reason") or "other")
			t = timefmt.parse_local(e.get("ts"))
			if e.get("action") == "start":
				starts.setdefault(key, t)
			elif e.get("action") == "end" and key in starts:
				t0 = starts.pop(key)
				if inw(t) and t0 is not None:
					rates["wait"] += max(int(t - t0), 0)
	return sec, rates, ov


_STATS_MOD = []


def _classify(tool, summary):
	"""Activity of a tool call (session-stats.py classify, loaded once)."""
	if not _STATS_MOD:
		try:
			from smk.usage import session_stats
			_STATS_MOD.append(session_stats)
		except Exception:
			_STATS_MOD.append(None)
	return _STATS_MOD[0].classify(tool, summary) if _STATS_MOD[0] else (tool or "other")


def _fmt_val(metric, v, unpriced=()):
	"""Format a metric value (tokens, time, usd, count) for tables; a usd value names the models UNPRICED."""
	return {"tokens": M.fmt_tokens, "time": M.fmt_dur, "usd": lambda x: M.P.usd_text(x, unpriced), "count": lambda x: str(int(x))}[metric](v)


def _trend(v, p):
	"""Percentage change of V against P as text (`new` when P is zero, empty without a previous value)."""
	if p is None:
		return ""
	if not p:
		return "new" if v else ""
	return f"{(v - p) * 100.0 / p:+.0f}%"


def _waiting_line(rates):
	"""Return wait times for the latest revision of each question and the number still open."""
	w = sorted(rates["q_waits"])
	if not w:
		return f"question wait (latest revision only): no wait times recorded in the window, {rates['q_open']} still open"
	return (f"question wait (latest revision only): {len(w)} answered, median {M.fmt_dur(w[len(w) // 2])}, longest {M.fmt_dur(w[-1])}, "
	        f"{rates['q_open']} still open")


def _outcome_lines(rates, part=None):
	"""Lines on the task outcomes and the question decisions of the window; PART "task" or "questions" limits them to one of the two.
	Closed tasks are split by their last recorded outcome, answers without a type and records without a readable time are shown, never guessed."""
	out = []
	if part in (None, "task"):
		closed, parts = rates["closed"], [f"{v} {k}" for k, v in sorted(rates["outcomes"].items(), key=lambda kv: (-kv[1], kv[0]))]
		if rates["closed_reopened"]:
			parts.append(f"{rates['closed_reopened']} closed then reopened")
		out.append(f"task outcomes: {closed} closed" + (f" ({', '.join(parts)})" if parts else "")
		           + f"; {rates['reopened']} reopened, {rates['reopened_open']} of them still open after the reopen")
	if part in (None, "questions"):
		types = [f"{k} {v}" for k, v in sorted(rates["answer_types"].items(), key=lambda kv: (-kv[1], kv[0]))]
		if rates["answers_untyped"]:
			types.append(f"{rates['answers_untyped']} without an answer type (not in the default-OK rate)")
		if rates["closure_marked"] and rates["answers_unmarked"]:
			types.append(f"{rates['answers_unmarked']} without a closure marker, closer unknown")
		out.append(f"question decisions (distinct questions, not events): asked {rates['q_asked']}, answered {rates['answered']}" + (f" ({', '.join(types)})" if types else "")
		           + (f", closed by the master {rates['master_closed']} (not answers, not default approvals)" if rates["master_closed"] else "")
		           + f", still open {rates['q_open']}")
	if rates["undated"]:
		out.append(f"note: {rates['undated']} record(s) without a readable time are in no window, so they are missing from every table")
	return out


def _waste_lines(ov):
	"""Biggest-waste lines: files read again without a change, largest single outputs, agents with the highest peak context (tokens + hint)."""
	out = []
	top = lambda d, n=3: sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
	rr = [(k, v) for k, v in top(ov["reread_files"]) if v]
	if rr:
		out.append("waste, files read again: " + "; ".join(f"{k[:60]} x{v}" for k, v in rr) + " (hint: search or read line ranges instead of re-reading)")
	if ov["outputs"]:
		out.append("waste, largest outputs: " + "; ".join(f"{k[:60]} {M.fmt_tokens(v)}" for k, v in top(ov["outputs"])) + " (hint: filter or limit the output)")
	if ov["long_agents"]:
		out.append("waste, longest agents (peak context): " + "; ".join(f"{k} {M.fmt_tokens(p)} ({M.fmt_dur(d)})" for p, k, d in sorted(ov["long_agents"], reverse=True)[:3])
		           + " (hint: split the job so one agent stays small)")
	return out


REPORT_TITLES = {"task": "tasks", "category": "task categories", "kind": "agent kinds", "model": "models", "provider": "providers", "kit": "kit versions",
                 "activity": "activities (tool calls)", "tool": "tools", "file": "files and commands", "questions": "questions"}
METRIC_NOTE = {"tokens": "tokens", "time": "time", "usd": "spend", "count": "count"}


def report(days=None, by=None, metric="tokens", top=10, md=False):
	"""Print the usage report tables (tokens, time, spend) with trends; MD writes a markdown file."""
	if by == "estimates":
		print("\n".join(estimate_report(days)))
		return
	if os.environ.get("MASTER_NO_STATS") != "1":
		M.run_stats(["record"], quiet=True)
	now = time.time()
	lo = now - float(days) * 86400 if days else 0
	cur, rates, ov = report_data(lo, now + 1)
	prev = report_data(lo - float(days) * 86400, lo)[0] if days else None
	sections = [by] if by else [s for s in REPORT_SECTIONS if s != "estimates"]
	out = [f"# Token and time report ({'last %s day(s), trend vs the %s day(s) before' % (days, days) if days else 'all time'}; "
	       f"{timefmt.format_local(fmt='%Y-%m-%d %H:%M')}; kit {M.kit_version()})"]
	if not by:
		base = sum(ov["base"]) // len(ov["base"]) if ov["base"] else 0
		peak = sum(ov["peak"]) // len(ov["peak"]) if ov["peak"] else 0
		out.append(f"overview: {ov['transcripts']} transcripts ({ov['sessions']} sessions, {ov['agents']} agents), {ov['requests']:,} requests, "
		           f"fresh {M.fmt_tokens(ov['fresh'])}, cache read {M.fmt_tokens(ov['cache_read'])}; base context avg {M.fmt_tokens(base)}, "
		           f"peak avg {M.fmt_tokens(peak)}; base x requests {M.fmt_tokens(ov['base_x_req'])}"
		           + (f" = {ov['base_x_req'] * 100.0 / ov['in']:.0f}% of input" if ov["in"] else ""))
		rr = f"{rates['reworked']}/{rates['closed']} closed tasks reworked" + (f" ({rates['reworked'] * 100.0 / rates['closed']:.0f}%)" if rates["closed"] else "")
		dk = f"{rates['default_ok']}/{rates['answers']} answers default-OK" + (f" ({rates['default_ok'] * 100.0 / rates['answers']:.0f}%)" if rates["answers"] else "")
		tw = rates["wait"] + rates["work"]
		ws = f"author wait {M.fmt_dur(rates['wait'])} vs agent time {M.fmt_dur(rates['work'])}" + (f" ({rates['wait'] * 100.0 / tw:.0f}% waiting)" if tw else "")
		out.append(f"rates: rework {rr}, {rates['rework_events']} rework events; {dk}; {ws}")
		out.append(_waiting_line(rates))
		out.extend(_outcome_lines(rates))
		lrows = [r for r in _jsonl(M.LEDGER) if (r.get("time") or "") >= timefmt.format_local(lo)]
		if lrows:
			out.append(unassigned_line(lrows))
		out.extend(token_totals_lines(lo or None, None, M.PROJECTS.selected if getattr(M, "PROJECTS", None) else None))
		out.extend(_waste_lines(ov))
		if ov["in"] or ov["rereads"] or ov["est_usd"] or ov["cold_spikes"]:
			chr_pct = (ov["cache_read"] * 100.0 / ov["in"]) if ov["in"] else 0.0
			eff = f"efficiency: cache hit {chr_pct:.0f}%, re-reads {ov['rereads']}"
			if ov["cold_spikes"] > 0:
				eff += f", cold-cache spikes {ov['cold_spikes']} ({M.fmt_tokens(ov['cold_tokens'])} fresh)"
			if ov["est_usd"] > 0 or ov.get("unpriced"):
				eff += f", est. spend {M.P.usd_text(ov['est_usd'], ov.get('unpriced'))}"
			out.append(eff)
		if ov.get("old_rows"):
			out.append(f"note: {ov['old_rows']} transcript row(s) recorded before 10.2.0 have activities by tool name only; "
			           "`master.py stats record --all` re-reads the transcripts that still exist")
	elif by in ("task", "questions"):
		out.extend(_outcome_lines(rates, by))
	if metric == "usd" and by in (None, "task", "category"):
		out.append("note: spend by task and task category counts only agent runs linked to a task, their fresh tokens at the input price; "
		           "all recorded transcripts with cache reads and output: --by provider")
	n_head = len(out)	# overview lines (all go into the markdown file)
	tables = []
	for s in sections:
		m = "count" if s == "questions" else metric
		if m == "usd" and s not in ("task", "category", "provider"):
			if by:	# asked for by name: say why there is no table
				out.append(f"no table: spend is not recorded by {s}; use --metric tokens or time")
				n_head = len(out)
			continue
		vals = cur[s][m] if m in cur[s] else {}
		names = cur[s].get("unpriced", {}) if m == "usd" else {}
		vals = {**dict.fromkeys(names, 0), **vals}	# a row whose whole usage has no price has no amount, but is listed
		if not vals and m != "count":	# a section without data for this metric: try the call counts (tools, activities)
			if by:
				out.append(f"no table: no {METRIC_NOTE[m]} recorded by {s} in this window")
				n_head = len(out)
			continue
		tot = sum(vals.values()) or 1
		if s == "questions":	# the rows overlap (all, task, agent, source ...): the share and the total are of the distinct questions asked
			tot = vals.get("all", 0)
			if not tot:
				continue
		pv = prev[s][m] if prev else None
		rows = sorted(vals.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
		what = METRIC_NOTE[m] + (" (cost weight: result tokens x later requests)" if s in ("activity", "tool", "file") and m == "tokens" else "")
		tables.append((f"{REPORT_TITLES[s]} by {what}", [(k, _fmt_val(m, v, names.get(k)), f"{v * 100.0 / tot:.0f}%", _trend(v, (pv or {}).get(k, 0) if pv is not None else None))
		                                               for k, v in rows], _fmt_val(m, tot if s == "questions" else sum(vals.values()), {n for ns in names.values() for n in ns})))
	def _shorten_label(s, max_len=60):
		"""Shorten a table label to MAX_LEN characters, keeping the prefix and the end of long paths."""
		if len(s) <= max_len:
			return s
		if ": " in s:
			pref, rest = s.split(": ", 1)
			if "/" in rest and len(pref) + 2 < max_len - 12:
				budget = max_len - len(pref) - 2
				parts = rest.split("/")
				tail = parts[-1]
				if len(parts) >= 2 and len(parts[-2]) + 1 + len(tail) <= budget - 6:
					tail = parts[-2] + "/" + tail
				head_len = max(budget - len(tail) - 4, 4)
				if head_len + 4 + len(tail) <= budget:
					return f"{pref}: {rest[:head_len]}.../{tail}"
				return f"{pref}: ...{rest[-(budget - 3):]}"
		half = (max_len - 3) // 2
		return s[:half] + "..." + s[-(max_len - 3 - half):]

	for title, rows, total in tables:
		out.append("")
		out.append(f"## {title} (total {total})")
		if not rows:
			out.append("  (no data)")
		short_rows = [(_shorten_label(k, 60), v, sh, tr) for k, v, sh, tr in rows]
		w = max([len(r[0]) for r in short_rows] + [10])
		for k, v, sh, tr in short_rows:
			out.append(f"  {k:{min(w, 60)}s} {v:>9s} {sh:>5s} {tr}".rstrip())
	print("\n".join(out))
	if md:
		d = M.CONFIG.get("report_dir")
		d = (d if os.path.isabs(d) else os.path.join(M.REPO, d)) if d else os.path.join(M.STATE_DIR, "reports")
		os.makedirs(d, exist_ok=True)
		p = os.path.join(d, "report-%s.md" % time.strftime("%Y%m%d-%H%M%S"))
		md_lines = [out[0], ""] + (["- " + x for x in out[1:n_head]] + [""] if not by else [])
		for title, rows, total in tables:
			md_lines += [f"## {title}", "", f"Total: {total}", "", "| item | value | share | trend |", "|---|---:|---:|---:|"]
			md_lines += [f"| {k.replace('|', '/')} | {v} | {sh} | {tr} |" for k, v, sh, tr in rows] + [""]
		with open(p, "w", encoding="utf-8") as f:
			f.write("\n".join(md_lines))
		print(f"\nreport written: {p}")
	return 0


MIN_ESTIMATE_TASKS = 5	# fewer finished tasks than this in a group = "too few data"
SIZE_BANDS = ((1800, "S <30m"), (7200, "M 30m-2h"), (28800, "L 2h-8h"), (None, "XL >8h"))	# bands of the first estimate
_EST_CACHE = {}


def size_band(seconds):
	"""Size band label of a planned duration in seconds."""
	return next(label for limit, label in SIZE_BANDS if limit is None or seconds < limit)


def _revision(path):
	"""What changes when the file at PATH is written or replaced, also with its old time kept."""
	st = os.stat(path)
	return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino


def estimate_rows(lo=0):
	"""[(task id, category, size band, first estimate s, actual s)] of finished tasks (state done) that have both: the FIRST estimate
	(initial_est_seconds) and recorded active time (accumulated_seconds)."""
	path = M.ledger_path()
	from smk.ledger import progress
	if not os.path.isfile(path):
		return []
	key = (path, _revision(path), lo)
	hit = _EST_CACHE.get(key)	# one look: another thread may clear the cache at any time
	if hit is not None:
		return hit
	state = progress.load()
	rows = []
	for r in progress.rows(state):
		t = r["task_id"]
		e, a = r.get("initial_est_seconds"), r.get("accumulated_seconds")
		if (r["state"] == "done" and (e or 0) > 0 and (a or 0) > 0 and (r.get("completed_at") or r.get("updated_at") or 0) >= lo):
			rows.append((t, state.values[f"T{t}"].get("category") or "uncategorized", size_band(e), float(e), float(a)))
	_EST_CACHE.clear()
	_EST_CACHE[key] = rows
	return rows


def _median(vals):
	"""Median of a non-empty list of numbers."""
	import statistics
	return statistics.median(vals)


def estimate_groups(rows):
	"""{(category, band): [n, median planned, median actual, median actual/planned]} of the rows from estimate_rows."""
	groups = {}
	for _t, cat, band, est, act in rows:
		groups.setdefault((cat, band), []).append((est, act))
	return {k: [len(v), _median([e for e, _a in v]), _median([a for _e, a in v]), _median([a / e for e, a in v])] for k, v in groups.items()}


def estimate_report(days=None):
	"""Lines of `report --by estimates`: per category and size band the number of finished tasks, median planned, median actual and their ratio."""
	lo = time.time() - float(days) * 86400 if days else 0
	rows = estimate_rows(lo)
	out = ["# Planned against actual time (first estimate against recorded active time of done tasks, " + ("last %s day(s)" % days if days else "all time") + ")"]
	if not rows:
		return out + ["  (no finished task has both a first estimate and recorded time)"]
	out.append("  %-34s %4s %10s %10s %7s" % ("category / size", "n", "planned", "actual", "ratio"))
	for (cat, band), (n, est, act, ratio) in sorted(estimate_groups(rows).items()):
		label = "%s / %s" % (cat, band)
		if n < MIN_ESTIMATE_TASKS:
			out.append("  %-34s %4d   too few data (fewer than %d tasks)" % (label, n, MIN_ESTIMATE_TASKS))
		else:
			out.append("  %-34s %4d %10s %10s %6.2fx" % (label, n, M.fmt_dur(est), M.fmt_dur(act), ratio))
	allr = [a / e for _t, _c, _b, e, a in rows]
	out.append("  %-34s %4d %10s %10s %6.2fx" % ("all tasks", len(rows), M.fmt_dur(_median([r[3] for r in rows])), M.fmt_dur(_median([r[4] for r in rows])), _median(allr))
	           if len(rows) >= MIN_ESTIMATE_TASKS else "  %-34s %4d   too few data (fewer than %d tasks)" % ("all tasks", len(rows), MIN_ESTIMATE_TASKS))
	return out


def estimate_hint(category, est_seconds):
	"""(expected actual seconds, text) from the median ratio actual/planned of finished tasks: the same category and size band, else the same
	category, else all tasks, each only with at least MIN_ESTIMATE_TASKS tasks; None when no scope has enough tasks."""
	if not est_seconds or est_seconds <= 0:
		return None
	rows, cat, band = estimate_rows(), category or "uncategorized", size_band(est_seconds)
	for what, sel in (("category %s, size %s" % (cat, band), [r for r in rows if r[1] == cat and r[2] == band]),
	                  ("category %s" % cat, [r for r in rows if r[1] == cat]), ("all categories", rows)):
		if len(sel) >= MIN_ESTIMATE_TASKS:
			ratio = _median([r[4] / r[3] for r in sel])
			return est_seconds * ratio, "expected %s = %.2fx the plan (median of %d similar tasks: %s)" % (M.fmt_dur(est_seconds * ratio), ratio, len(sel), what)
	return None


SIMILAR_MIN_TASKS = 3	# fewer finished tasks than this in a scope = the next wider scope
SIMILAR_MAX_SECONDS = 4 * 3600	# a sample counts at most this long (outlier cap); the estimate is at least a minute
SIMILAR_DEFAULT_SECONDS = 1800	# without any history
_ACTIVE_CACHE = {}


def active_rows():
	"""[(project, category, active seconds)] of finished tasks with recorded active time."""
	path = M.ledger_path()
	from smk.ledger import progress
	if not os.path.isfile(path):
		return []
	key = (path, _revision(path))
	hit = _ACTIVE_CACHE.get(key)
	if hit is not None:
		return hit
	rows = active_rows_from(progress.load())
	_ACTIVE_CACHE.clear()
	_ACTIVE_CACHE[key] = rows
	return rows


def active_rows_from(state):
	"""Return recorded durations from the caller's ledger revision."""
	from smk.ledger import progress
	rows = []
	for r in progress.rows(state):
		if r["state"] == "done" and (r.get("accumulated_seconds") or 0) > 0:
			task = state.values["T%d" % r["task_id"]]
			rows.append((task.get("project") or "", task.get("category") or "", float(r["accumulated_seconds"])))
	return rows


def similar_estimate(project="", category="", rows=None):
	"""(seconds, scope) fallback estimate of a task nobody estimated: the median active time of finished tasks of the same project and
	category, else the same category, else all tasks, each with at least SIMILAR_MIN_TASKS samples; each sample counts at most SIMILAR_MAX_SECONDS. No history: (SIMILAR_DEFAULT_SECONDS, "default"). Nothing is stored."""
	rows = active_rows() if rows is None else rows
	project, category = project or "", category or ""
	scopes = (("project and category", [r for r in rows if category and project and r[0] == project and r[1] == category]),
	          ("category", [r for r in rows if category and r[1] == category]), ("all tasks", list(rows)))
	for what, sel in scopes:
		if len(sel) >= SIMILAR_MIN_TASKS:
			return max(60, int(round(_median([min(r[2], SIMILAR_MAX_SECONDS) for r in sel])))), what
	return SIMILAR_DEFAULT_SECONDS, "default"


def estimate_hint_task(task_id, est_seconds):
	"""estimate_hint for task TASK_ID: its ledger category is looked up first."""
	try:
		cat = (M.task_facts(M.ledger_events(False)).get(int(task_id)) or {}).get("category")
	except Exception:
		cat = None
	return estimate_hint(cat, est_seconds)


def cohort_report(args, cohort_runs):
	"""Compare per-run samples by kind from the recorded statistics and token ledger."""
	usage = "usage: master.py report --baseline FROM..TO --current FROM..TO (ordered UTC dates YYYY-MM-DD, exclusive ends)"
	ranges = [M._opt(args, opt, usage=usage) for opt in ("--baseline", "--current")]
	windows = []
	for span in ranges:
		start, _, end = (span or "").partition("..")
		lo, hi = (timefmt.parse_utc(day, "%Y-%m-%d") for day in (start, end))
		if args or lo is None or hi is None or lo >= hi or (windows and lo < windows[0][1]):
			raise KitError(usage, code=2)
		windows.append((lo, hi))
	stats = _jsonl(os.path.join(M.STATE_DIR, "session-stats.jsonl"))
	project = M.PROJECTS.selected if M.PROJECTS else None
	groups = {}
	for ts, kind, tokens, measured in cohort_runs(stats, _jsonl(M.LEDGER), project):
		for i, (lo, hi) in enumerate(windows):
			if ts is not None and lo <= ts < hi:
				groups.setdefault(kind, [[], []])[i].append((tokens, measured))

	def context(rows, field):
		"""Show the denominator when context is available for only some runs."""
		values = [M._num(r.get(field)) for _, r in rows if r and M._num(r.get(field)) > 0]
		return f"{_median(values):g} ({len(values)})" if values else "-"

	print(f"UTC [start, end)   baseline {ranges[0]}   current {ranges[1]}")
	print("kind | period | measured | estimated | total tokens | median tokens | change | median base (n) | median peak (n)")
	for kind, pair in sorted(groups.items()):
		base = None
		for period, rows in zip(("baseline", "current"), pair):
			values = [tokens for tokens, _ in rows]
			estimated = sum(row is None for _, row in rows)
			median = _median(values) if values else None
			change = _trend(median, base) if median is not None and base else "-"
			print(f"{kind} | {period} | {len(rows) - estimated} | {estimated} | {sum(values)} | "
			      f"{median if values else '-'} | {change} | {context(rows, 'base_context')} | {context(rows, 'peak_context')}")
			base = median
	if not groups:
		print("(no recorded runs in either period)")


def report_cmd(args, cohort_runs=None):
	"""Parse `master.py report` arguments and run report(); a wrong argument prints the usage and exits 2."""
	args = list(args)
	if "--baseline" in args or "--current" in args:
		return cohort_report(args, cohort_runs)
	usage = ("usage: master.py report [--daily|--weekly|--monthly|--days D] [--by " + "|".join(REPORT_SECTIONS) + "] [--metric tokens|time|usd] [--top N] [--md]")
	md = "--md" in args
	args = [a for a in args if a != "--md"]
	period = {"--daily": "1", "--weekly": "7", "--monthly": "30"}	# 10.3.0: period shortcuts (trend = the previous period of the same length)
	chosen = [p for p in period if p in args]
	if len(chosen) > 1 or (chosen and "--days" in args):
		raise KitError(usage + "\n  missing or wrong: use one of --daily, --weekly, --monthly, --days D", code=2)
	args = [a for a in args if a not in period]
	days, by, metric, top = M._opt(args, "--days", usage=usage), M._opt(args, "--by", usage=usage), M._opt(args, "--metric", "tokens", usage), M._opt(args, "--top", "10", usage)
	if chosen:
		days = period[chosen[0]]
	if args or (by and by not in REPORT_SECTIONS) or metric not in ("tokens", "time", "usd") or not str(top).isdigit() \
			or (days is not None and M._num(days, None) is None):
		raise KitError(usage + "\n  missing or wrong: " + (" ".join(args) or "a flag value"), code=2)
	report(days, by, metric, int(top), md)
