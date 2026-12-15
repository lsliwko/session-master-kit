#!/usr/bin/env python3
"""Reporting & token analytics for session-master-kit (lazy-loaded by master.py)."""
import calendar
import json
import os
import sys
import time


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util as _ilu
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _ilu.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"))
			mod = _ilu.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()

open = PC.text_open  # text files are UTF-8 on every OS (plain open() off Windows)

M = globals().get("M")


def bind(master_mod):
	"""Bind the loaded master module as M (the shared namespace of the reporting functions)."""
	global M
	M = master_mod


def tokens_report(days=None):
	"""Token ledger: total per kind and per model, and the 10 biggest agents."""
	rows = []
	try:
		with open(M.LEDGER) as f:
			rows = [json.loads(l) for l in f if l.strip()]
	except FileNotFoundError:
		pass
	cut = None
	if days:
		cut = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - float(days) * 86400))
		rows = [r for r in rows if r.get("time", "") >= cut]
	task_rows = M.task_token_rows(cut)	# 10.2.0: per-task section from the tasks ledger
	if not rows and not task_rows:
		print("token ledger empty (master.py agent-done AGENT --tokens N [--model M] [--kind K])")
		return
	if task_rows:
		print("by task:")
		for line in M.task_token_lines(task_rows, 10 ** 6):
			print("  " + line)
		unl = [r for r in rows if not r.get("tasks")]
		print(f"  on tasks: {sum(t for _, t, _, _ in task_rows):,}; unlinked agents: {len(unl)} ({sum(r.get('tokens', 0) for r in unl):,} tokens)")
	if not rows:
		return
	for key in ("kind", "model"):
		agg = {}
		for r in rows:
			a = agg.setdefault(r.get(key, "?"), [0, 0])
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
# token ledger (token-ledger.jsonl: agents, kind, model, seconds), the tasks/questions ledger (task tokens/time/spend/waits/rework,
# question provenance and answer types) and the stats ledger (session-stats.jsonl: per transcript tools, activities, targets with
# cost weight = result tokens x later requests, and tool-call seconds). With --days D every table compares with the D days before.
REPORT_SECTIONS = ("task", "category", "kind", "model", "provider", "kit", "activity", "tool", "file", "questions")


def _utc_epoch(s):
	"""Epoch seconds of a UTC `YYYY-MM-DDTHH:MM` timestamp, or None."""
	try:
		return calendar.timegm(time.strptime(str(s)[:16], "%Y-%m-%dT%H:%M"))
	except Exception:
		return None


def _jsonl(path):
	"""Read the JSON objects of a JSONL file (invalid lines are skipped)."""
	out = []
	try:
		with open(path, encoding="utf-8") as f:
			for l in f:
				try:
					d = json.loads(l)
					if isinstance(d, dict):
						out.append(d)
				except ValueError:
					pass
	except OSError:
		pass
	return out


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


def report_data(lo, hi):
	"""All report numbers of the window [lo, hi) (epoch seconds) as {section: {metric: {label: value}}} + rates + overview."""
	inw = lambda t: t is not None and lo <= t < hi
	evs = M.ledger_events(False) if os.path.exists(M.ledger_path()) else []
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

	def cat(n):
		"""Category of task N: its recorded category, else the most common of its token kinds, else inferred from the agent job names,
		the "doing: JOB" status texts and the title (infer_category), else uncategorized."""
		c = (facts.get(n) or {}).get("category")
		if c:
			return c
		cs = [M.kind_category(k) for k in kinds_of.get(n, [])]
		cs = [c for c in cs if c]
		if cs:
			return max(set(cs), key=cs.count)
		return infer_category(agents_of.get(n, []) + [x for x in status_of.get(n, []) if x.lower().startswith("doing")], titles.get(n, "")) or "uncategorized"
	label = lambda n: f"T{n} {titles.get(n, '')}".strip()
	for e in evs:
		t = M._epoch(e.get("ts"))
		if e.get("kind") != "t" or not inw(t):
			continue
		try:
			n = int(e["id"])
		except Exception:
			continue
		if e.get("event") == "tokens":
			for m, v in (("tokens", int(M._num(e.get("tokens")))), ("time", int(M._num(e.get("seconds"))))):
				add("task", m, label(n), v)
				add("category", m, cat(n), v)
				add("kit", m, e.get("kit") or "before 10.2.0", v)
			est = M.P.estimate_usd({"model": e.get("model"), "input": int(M._num(e.get("tokens")))}, M.CONFIG.get("pricing"))	# as the tasks panel
			add("task", "usd", label(n), est)
			add("category", "usd", cat(n), est)
		elif e.get("event") == "spend":
			add("task", "usd", label(n), M._num(e.get("usd")))
			add("category", "usd", cat(n), M._num(e.get("usd")))
	for r in _jsonl(M.LEDGER):	# token ledger: agents
		if not inw(M._epoch(r.get("time"))):
			continue
		for m, v in (("tokens", int(M._num(r.get("tokens")))), ("time", int(M._num(r.get("seconds"))))):
			add("kind", m, r.get("kind") or "?", v)
			add("model", m, r.get("model_id") or r.get("model") or "?", v)
		add("kind", "count", r.get("kind") or "?", 1)
		add("model", "count", r.get("model_id") or r.get("model") or "?", 1)
	ov = {"transcripts": 0, "sessions": 0, "agents": 0, "reviews": 0, "requests": 0, "fresh": 0, "cache_read": 0, "base": [], "peak": [], "base_x_req": 0, "in": 0, "rereads": 0, "est_usd": 0.0, "cold_spikes": 0, "cold_tokens": 0}
	pricing_cfg = M.CONFIG.get("pricing")
	review_models = M.P.review_models()
	for r in _jsonl(os.path.join(M.STATE_DIR, "session-stats.jsonl")):	# stats ledger: transcripts
		if not inw(_utc_epoch(r.get("start"))):
			continue
		ov["transcripts"] += 1
		is_rev = r.get("kind") == "review" or r.get("model") in review_models	# also rows recorded before T80
		ov["reviews" if is_rev else ("sessions" if r.get("kind") == "session" else "agents")] += 1	# T80: approval reviewers apart
		ov["requests"] += int(M._num(r.get("requests")))
		fresh_val = int(M._num(r.get("fresh"))) or int(M._num(r.get("input")) + M._num(r.get("cache_creation")) + M._num(r.get("output")))
		ov["fresh"] += fresh_val
		ov["cache_read"] += int(M._num(r.get("cache_read")))
		ov["in"] += int(M._num(r.get("total_in")))
		ov["rereads"] += sum(max(int(M._num(c)) - 1, 0) for c in (r.get("reread") or {}).values())
		ov["cold_spikes"] += int(M._num(r.get("cold_cache_spikes")))
		ov["cold_tokens"] += int(M._num(r.get("cold_cache_tokens")))
		row_usd = M.P.estimate_usd(r, pricing_cfg)
		ov["est_usd"] += row_usd
		prov = r.get("provider") or M.P.DEFAULT_PROVIDER
		add("provider", "tokens", prov, fresh_val)
		add("provider", "time", prov, int(M._num(r.get("duration_s"))))
		add("provider", "usd", prov, row_usd)
		add("provider", "count", prov, 1)
		if r.get("base_context"):
			ov["base"].append(int(r["base_context"]))
			ov["base_x_req"] += int(r["base_context"]) * int(M._num(r.get("requests")))
		if r.get("peak_context"):
			ov["peak"].append(int(r["peak_context"]))
		if r.get("model") and r.get("kind") == "session":	# sessions are not in the token ledger: their fresh tokens per model
			add("model", "tokens", r["model"] + " (sessions)", int(M._num(r.get("fresh"))))
		for k, v in (r.get("tools") or {}).items():
			add("tool", "tokens", k, int(M._num(v.get("cost_weight"))))
			add("tool", "time", k, M._num(v.get("seconds")))
			add("tool", "count", k, int(M._num(v.get("calls"))))
		acts = r.get("activities")
		if acts is None:	# rows recorded before 10.2.0: classify by tool name only
			ov["old_rows"] = ov.get("old_rows", 0) + 1
			acts = {}
			for k, v in (r.get("tools") or {}).items():
				a = acts.setdefault(_classify(k, ""), {"cost_weight": 0, "seconds": 0, "calls": 0})
				for f in ("cost_weight", "seconds", "calls"):
					a[f] += M._num(v.get(f))
		for k, v in acts.items():
			add("activity", "tokens", k, int(M._num(v.get("cost_weight"))))
			add("activity", "time", k, M._num(v.get("seconds")))
			add("activity", "count", k, int(M._num(v.get("calls"))))
		for b in (r.get("targets") or [{"tool": b.get("tool"), "what": b.get("what"), "cost_weight": int(M._num(b.get("tokens"))) * int(M._num(b.get("later_requests")))}
		                               for b in r.get("biggest") or []]):
			k = f"{b.get('tool')}: {str(b.get('what'))[:70]}"
			add("file", "tokens", k, int(M._num(b.get("cost_weight"))))
			add("file", "time", k, M._num(b.get("seconds")))
	# questions: provenance counts, answer types; tasks: rework, waits
	rates = {"closed": 0, "reworked": 0, "rework_events": 0, "answers": 0, "default_ok": 0, "wait": 0, "work": sum(sec["task"]["time"].values())}
	for e in evs:
		t = M._epoch(e.get("ts"))
		if not inw(t):
			continue
		k, ev = e.get("kind"), e.get("event")
		if k == "q" and ev == "add" and not e.get("imported"):
			add("questions", "count", "all", 1)
			for f in ("task", "agent", "session_name", "model", "source", "category"):
				if f == "task":
					for t in M._submod("ledger").task_ids(e.get(f)):
						add("questions", "count", f"task T{t}", 1)
				elif e.get(f):
					add("questions", "count", f"{f.replace('session_name', 'session')} " + str(e[f]), 1)
			for b in e.get("blocks") or []:
				add("questions", "count", f"blocks T{b}", 1)
		elif k == "q" and ev in ("answer", "superseded") and not e.get("imported"):
			at = e.get("answer_type") or ("superseded" if ev == "superseded" else None)
			if at:
				rates["answers"] += 1
				rates["default_ok"] += at == "default-ok"
		elif k == "t" and ev == "done" and not e.get("imported"):	# distinct tasks closed in the window
			rates.setdefault("closed_ids", set()).add(int(e["id"]))
		elif k == "t" and (ev == "rework" or (ev == "reopen" and e.get("reason"))):
			rates["rework_events"] += 1
	ids = rates.pop("closed_ids", set())
	rates["closed"] = len(ids)
	rates["reworked"] = sum(1 for n in ids if (facts.get(n) or {}).get("rework"))
	starts = {}	# waits that ended in the window
	for e in evs:
		if e.get("kind") == "t" and e.get("event") == "wait":
			key = (e.get("id"), e.get("reason") or "other")
			t = M._epoch(e.get("ts"))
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
			import importlib.util
			spec = importlib.util.spec_from_file_location("session_stats_kit", os.path.join(M.KIT_DIR, "session-stats.py"))
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
			_STATS_MOD.append(mod)
		except Exception:
			_STATS_MOD.append(None)
	return _STATS_MOD[0].classify(tool, summary) if _STATS_MOD[0] else (tool or "other")


def _fmt_val(metric, v):
	"""Format a metric value (tokens, time, usd, count) for tables."""
	return {"tokens": M.fmt_tokens, "time": M.fmt_dur, "usd": lambda x: f"${x:,.2f}", "count": lambda x: str(int(x))}[metric](v)


def _trend(v, p):
	"""Percentage change of V against P as text (`new` when P is zero, empty without a previous value)."""
	if p is None:
		return ""
	if not p:
		return "new" if v else ""
	return f"{(v - p) * 100.0 / p:+.0f}%"


REPORT_TITLES = {"task": "tasks", "category": "task categories", "kind": "agent kinds", "model": "models", "provider": "providers", "kit": "kit versions",
                 "activity": "activities (tool calls)", "tool": "tools", "file": "files and commands", "questions": "questions"}
METRIC_NOTE = {"tokens": "tokens", "time": "time", "usd": "spend", "count": "count"}


def report(days=None, by=None, metric="tokens", top=10, md=False):
	"""Print the usage report tables (tokens, time, spend) with trends; MD writes a markdown file."""
	if os.environ.get("MASTER_NO_STATS") != "1":
		M.run_stats(["record"], quiet=True)
	now = time.time()
	lo = now - float(days) * 86400 if days else 0
	cur, rates, ov = report_data(lo, now + 1)
	prev = report_data(lo - float(days) * 86400, lo)[0] if days else None
	sections = [by] if by else list(REPORT_SECTIONS)
	out = [f"# Token and time report ({'last %s day(s), trend vs the %s day(s) before' % (days, days) if days else 'all time'}; "
	       f"{time.strftime('%Y-%m-%d %H:%M')}; kit {M.kit_version()})"]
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
		if ov["in"] or ov["rereads"] or ov["est_usd"] or ov["cold_spikes"]:
			chr_pct = (ov["cache_read"] * 100.0 / ov["in"]) if ov["in"] else 0.0
			eff = f"efficiency: cache hit {chr_pct:.0f}%, re-reads {ov['rereads']}"
			if ov["cold_spikes"] > 0:
				eff += f", cold-cache spikes {ov['cold_spikes']} ({M.fmt_tokens(ov['cold_tokens'])} fresh)"
			if ov["est_usd"] > 0:
				eff += f", est. spend ${ov['est_usd']:,.2f}"
			out.append(eff)
		if ov.get("old_rows"):
			out.append(f"note: {ov['old_rows']} transcript row(s) recorded before 10.2.0 have activities by tool name only; "
			           "`master.py stats record --all` re-reads the transcripts that still exist")
	tables = []
	for s in sections:
		m = "count" if s == "questions" else metric
		if m == "usd" and s not in ("task", "category", "provider"):
			continue
		vals = cur[s][m] if m in cur[s] else {}
		if not vals and m != "count":	# a section without data for this metric: try the call counts (tools, activities)
			continue
		tot = sum(vals.values()) or 1
		pv = prev[s][m] if prev else None
		rows = sorted(vals.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
		what = METRIC_NOTE[m] + (" (cost weight: result tokens x later requests)" if s in ("activity", "tool", "file") and m == "tokens" else "")
		tables.append((f"{REPORT_TITLES[s]} by {what}", [(k, _fmt_val(m, v), f"{v * 100.0 / tot:.0f}%", _trend(v, (pv or {}).get(k, 0) if pv is not None else None))
		                                               for k, v in rows], _fmt_val(m, sum(vals.values()))))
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
		md_lines = [out[0], ""] + (["- " + out[1], "- " + out[2], ""] if not by else [])
		for title, rows, total in tables:
			md_lines += [f"## {title}", "", f"Total: {total}", "", "| item | value | share | trend |", "|---|---:|---:|---:|"]
			md_lines += [f"| {k.replace('|', '/')} | {v} | {sh} | {tr} |" for k, v, sh, tr in rows] + [""]
		with open(p, "w", encoding="utf-8") as f:
			f.write("\n".join(md_lines))
		print(f"\nreport written: {p}")
	return 0


def report_cmd(args):
	"""Parse `master.py report` arguments and run report(); a wrong argument prints the usage and exits 2."""
	args = list(args)
	usage = ("usage: master.py report [--daily|--weekly|--monthly|--days D] [--by " + "|".join(REPORT_SECTIONS) + "] [--metric tokens|time|usd] [--top N] [--md]")
	md = "--md" in args
	args = [a for a in args if a != "--md"]
	period = {"--daily": "1", "--weekly": "7", "--monthly": "30"}	# 10.3.0: period shortcuts (trend = the previous period of the same length)
	chosen = [p for p in period if p in args]
	if len(chosen) > 1 or (chosen and "--days" in args):
		sys.stderr.write(usage + "\n  missing or wrong: use one of --daily, --weekly, --monthly, --days D\n")
		sys.exit(2)
	args = [a for a in args if a not in period]
	days, by, metric, top = M._opt(args, "--days", usage=usage), M._opt(args, "--by", usage=usage), M._opt(args, "--metric", "tokens", usage), M._opt(args, "--top", "10", usage)
	if chosen:
		days = period[chosen[0]]
	if args or (by and by not in REPORT_SECTIONS) or metric not in ("tokens", "time", "usd") or not str(top).isdigit() \
			or (days is not None and M._num(days, None) is None):
		sys.stderr.write(usage + "\n  missing or wrong: " + (" ".join(args) or "a flag value") + "\n")
		sys.exit(2)
	report(days, by, metric, int(top), md)
