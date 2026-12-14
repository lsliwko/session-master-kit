#!/usr/bin/env python3
"""Token + tool statistics of Claude Code sessions and their sub-agents, read from the transcripts (session-master kit 9.1.0;
10.2.0: per-row "activities" (tool calls classified by DEFAULT_ACTIVITIES / config "report"), "targets" (top 15 tool+target by cost
weight), "fresh" tokens and seconds per tool call (tool_use -> tool_result); read by `master.py report`).

Usage (project root; normally through `master.py stats`):
  session-stats.py brief                       record the newest session + its sub-agents and print 3 summary lines
  session-stats.py show [SESSION_ID]           one session (default: newest) + its sub-agents, nothing written
  session-stats.py record [SESSION_ID|--all]   as show, and upsert rows into the ledger
  session-stats.py summary [--days N]          where the tokens go, over the whole ledger (tools, files, agents)
  session-stats.py agent-tokens AGENT          tokens of one sub-agent from the ledger: "<tokens> <model>" (AGENT = agent id or a word of its
                                               description); prints nothing when unknown
Ledger: <state dir>/session-stats.jsonl; state dir = $CLAUDE_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name>
(the same folder master.py uses). One row per transcript (session or sub-agent); rerun replaces the row.
Transcripts: $CLAUDE_TRANSCRIPTS_DIR, else ($CLAUDE_CONFIG_DIR or ~/.claude)/projects/<project path with every non-alphanumeric char -> "-">.

Per transcript: API requests (deduped by message id), input / cache_read / cache_creation / output tokens, peak + last context,
model, duration; tool calls per tool with the size of what they returned (chars/4 ~ tokens: that is what lands in context and is
re-read from cache on every later request); the biggest results; files Read more than once; sub-agent briefs' size; for main sessions the
tokens of the first 20 requests ("start_requests": [input, cache_read, cache_creation, output] each; the warm-up cost used by
`context-tune`).
"cost weight" = result tokens x requests that followed it (each later request re-reads it from cache): the real price of a big output.
"""
import glob, importlib.util, json, os, re, sys, time
from collections import Counter, defaultdict
from datetime import datetime, timezone


KIT_DIR = os.path.dirname(os.path.abspath(__file__))
_prev_bc = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_pspec = importlib.util.spec_from_file_location("session_master_providers", os.path.join(KIT_DIR, "providers.py"))
P = importlib.util.module_from_spec(_pspec)
_pspec.loader.exec_module(P)
sys.dont_write_bytecode = _prev_bc


def find_project():
	"""10.0.0 / 10.4.0: in <project>/session-master-kit/ -> <project>; else project env var or nearest VCS/agent root."""
	if os.path.basename(KIT_DIR) == "session-master-kit":
		return os.path.dirname(KIT_DIR)
	p = P.env_project_dir()
	if p:
		return p
	d = os.getcwd()
	while d != os.path.dirname(d):
		if any(os.path.isdir(os.path.join(d, m)) for m in (".git", ".claude", ".agents", ".gemini", ".codex")):
			return d
		d = os.path.dirname(d)
	return os.getcwd()


def _state_dir_config(project):
	"""Config "state_dir" (session-master-kit/session-master-config.json wins over .claude/session-master-config.json), else None."""
	v = P.load_config(project, KIT_DIR).get("state_dir")
	return os.path.join(project, os.path.expanduser(v)) if v else None


def _config(project):
	"""Merged config (.claude/session-master-config.json, then session-master-kit/session-master-config.json; later keys win)."""
	return P.load_config(project, KIT_DIR)


# 10.2.0: activity of a tool call = the first rule that matches (tools: tool names; tools_match: regex on the tool name; match: regex on
# the call summary = file path / command / pattern, case-insensitive). Config "report": {"activities": [...]} replaces these rules,
# "activities_add": [...] puts rules in front of them. No rule matches -> "other".
DEFAULT_ACTIVITIES = [
	{"name": "agent spawning", "tools": ["Agent", "Task", "SendMessage", "TaskStop"]},
	{"name": "waiting/monitoring", "tools": ["Monitor", "TaskOutput", "BashOutput", "KillShell"]},
	{"name": "waiting/monitoring", "tools": ["Bash"], "match": r"\b(sleep|proc-wait|wait|watch|pgrep|tail\s+-f|status-all|procs|ps)\b"},
	{"name": "compile/test runs", "tools": ["Bash"], "match": r"\b(compile|javac|gradle|gradlew|mvn|ant|make|cmake|pytest|unittest|junit|"
	                                                           r"tests?|build|tsc|cargo|npm\s+(run|test|ci)|yarn|go\s+(build|test))\b"},
	{"name": "image work", "match": r"\.(png|jpe?g|gif|webp|bmp|tiff?)\b|screenshot|\b(sips|magick|convert|ffmpeg|img)\b"},
	{"name": "image work", "tools_match": r"screenshot|image"},
	{"name": "editing", "tools": ["Edit", "Write", "MultiEdit", "NotebookEdit"]},
	{"name": "reading docs", "tools": ["Read", "Grep", "Glob", "Bash"], "match": r"\.(md|txt|rst|adoc|html?)\b|doc-search"},
	{"name": "reading code", "tools": ["Read"], "match": r"\.(java|kt|scala|py|js|mjs|ts|tsx|jsx|go|rs|c|cc|cpp|h|hpp|cs|swift|m|rb|php|sh|"
	                                                     r"xml|json|ya?ml|toml|gradle|properties|sql)\b"},
	{"name": "searching", "tools": ["Grep", "Glob", "ToolSearch"]},
	{"name": "searching", "tools": ["Bash"], "match": r"^\s*(grep|rg|find|ls|fd|ag)\b|code-search"},
	{"name": "web", "tools": ["WebFetch", "WebSearch"]},
	{"name": "reading other", "tools": ["Read"]},
	{"name": "shell other", "tools": ["Bash"]},
]


def activity_rules(cfg):
	"""Compile the activity rules from config `report` (`activities_add` first, then `activities` or the defaults); bad rules are skipped."""
	rep = cfg.get("report") if isinstance(cfg.get("report"), dict) else {}
	rules = list(rep.get("activities_add") or []) + list(rep.get("activities") or DEFAULT_ACTIVITIES)
	out = []
	for r in rules:	# a rule with a bad regex or no condition is skipped
		try:
			if not isinstance(r, dict) or not r.get("name") or not (r.get("tools") or r.get("tools_match") or r.get("match")):
				continue
			out.append((r["name"], set(r.get("tools") or []), re.compile(r["tools_match"], re.I) if r.get("tools_match") else None,
			            re.compile(r["match"], re.I) if r.get("match") else None))
		except (re.error, TypeError):
			continue
	return out


def classify(tool, summary, rules=None):
	"""Return the name of the first activity rule matching a tool call, else "other"."""
	for name, tools, tm, m in (ACTIVITY_RULES if rules is None else rules):
		if tools and tool not in tools:
			continue
		if tm and not tm.search(tool or ""):
			continue
		if m and not m.search(summary or ""):
			continue
		return name
	return "other"


CWD = find_project()
ACTIVITY_RULES = activity_rules(_config(CWD))
PROJ = os.environ.get("CLAUDE_TRANSCRIPTS_DIR") or os.path.join(
	os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "projects", re.sub(r"[^A-Za-z0-9]", "-", CWD))
STATE = P.env_state_dir() or _state_dir_config(CWD) or os.path.expanduser("~/.cache/claude-master/" + os.path.basename(CWD))
LEDGER = os.path.join(STATE, "session-stats.jsonl")


def short(inp):
	"""One-line summary (<= 90 chars) of a tool call input: its file path, command, pattern, query or other main argument."""
	if not isinstance(inp, dict):
		return ""
	for k in ("file_path", "command", "pattern", "query", "url", "description", "prompt", "skill", "to"):
		if k in inp and inp[k]:
			v = str(inp[k]).replace(CWD + "/", "").replace("\n", " ")
			return v[:90]
	return json.dumps(inp)[:90]


def _read_key(inp):
	"""Read deduplication key: includes line range (StartLine/EndLine or offset/limit) so paginated reads aren't counted as re-reads."""
	base = short(inp)
	if not isinstance(inp, dict):
		return base
	s = inp.get("StartLine") if inp.get("StartLine") is not None else inp.get("offset")
	e = inp.get("EndLine") if inp.get("EndLine") is not None else inp.get("limit")
	if s is None and e is None:
		return base
	return f"{base}:{s or ''}-{e or ''}"


COLD_SPIKE_THRESHOLD = 30000
START_REQUESTS = 20	# per-request tokens of this many first requests go into "start_requests" (warm-up cost for context tuning)


def result_len(content):
	"""Approximate size in characters of a tool result (text length; a fixed cost per image)."""
	if isinstance(content, str):
		return len(content)
	n = 0
	if isinstance(content, list):
		for c in content:
			if isinstance(c, dict):
				if c.get("type") == "text":
					n += len(c.get("text") or "")
				elif c.get("type") == "image":
					n += 6000  # ~1.5k tokens per screenshot, counted as chars*4
				else:
					n += len(json.dumps(c))
	return n


def _ts(s):
	"""Transcript timestamp (ISO, UTC 'Z' or offset) -> epoch seconds, else None."""
	if not s:
		return None
	try:
		if not isinstance(s, str) or len(s) < 19:
			return None
		dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
		return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
	except (ValueError, OverflowError, OSError):
		return None


class _SessionTiming:
	"""Measure recorded turns, falling back to short gaps between transcript events."""
	def __init__(self):
		"""Start with no events seen."""
		self.first = self.last = self.turn_start = None
		self.turn_seconds = self.short_gaps = 0.0
		self.complete = self.incomplete = False

	def observe(self, ts, kind):
		"""Feed one transcript event (timestamp and kind): tracks the first/last stamp, short gaps and turn boundaries."""
		stamp = _ts(ts)
		if stamp is None or (self.last is not None and stamp < self.last):
			if kind in ("task_started", "task_complete", "turn_aborted"):
				self.incomplete = True
			return
		if self.first is None:
			self.first = stamp
		if self.last is not None and stamp - self.last <= 300:
			self.short_gaps += stamp - self.last
		self.last = stamp
		if kind == "task_started":
			if self.turn_start is not None:
				self.incomplete = True
			self.turn_start = stamp
		elif kind in ("task_complete", "turn_aborted"):
			if self.turn_start is None:
				self.incomplete = True
			else:
				self.turn_seconds += stamp - self.turn_start
				self.turn_start = None
				self.complete = True

	def summary(self):
		"""Return start, duration, active seconds and the basis of the active-time figure (turns, partial, estimate)."""
		start = datetime.fromtimestamp(self.first, timezone.utc).strftime("%Y-%m-%dT%H:%M") if self.first is not None else ""
		span = self.last - self.first if start else 0
		active, basis = None, ""
		if not self.incomplete and (self.complete or self.turn_start is not None) and span > 0:
			active, basis = self.turn_seconds, "turns"
			if self.turn_start is not None:
				active += self.last - self.turn_start
				basis = "partial"
		elif self.short_gaps > 0:
			active, basis = self.short_gaps, "estimate"
		return {"start": start, "duration_s": int(span), "active_s": int(active) if active is not None else None,
		        "active_basis": basis}


def _transcript_lines(path):
	"""Yield the lines of a transcript file, decoding UTF-8 leniently."""
	with open(path, encoding="utf-8", errors="replace") as transcript:
		yield from transcript


def analyse(path, kind, provider=None):
	"""Return the ledger row of the transcript PATH (KIND "session" or "agent"): tokens, context, timing, tools, start_requests."""
	fmt = P.detect_transcript_format(path)
	prov = provider or ("gemini" if fmt in ("antigravity", "gemini-cli") else ("gpt" if fmt == "codex" else "claude"))
	seen_ids, usage = set(), Counter()
	peak = last = first = 0
	model = ""
	effort = ""
	timing = _SessionTiming()
	tools = {}  # tool_use id -> (name, summary, request index, t_use)
	per_tool = defaultdict(lambda: [0, 0, 0, 0])  # calls, result chars, cost weight, seconds (10.2.0: tool_use -> tool_result)
	big, reads = [], Counter()
	req_index = 0
	results = []  # (request index at result, chars, name, summary, sec, timestamp, model)
	brief_chars = 0
	cold_spikes = 0
	cold_tokens = 0
	start_reqs = []  # [input, cache_read, cache_creation, output] of the first START_REQUESTS requests

	if fmt in ("antigravity", "gemini-cli", "codex"):
		parser = {"antigravity": P.parse_antigravity_transcript,
		          "gemini-cli": P.parse_gemini_cli_transcript,
		          "codex": P.parse_codex_transcript}[fmt]
		for ev in (parser(path, include_timing=True) if fmt == "codex" else parser(path)):
			ts = ev.get("ts")
			ek = ev.get("kind")
			timing.observe(ts, ek)
			if ek == "request":
				req_index += 1
				ev_in = ev.get("input") or 0
				ev_cr = ev.get("cache_read") or 0
				usage["input_tokens"] += ev_in
				usage["cache_read_input_tokens"] += ev_cr
				usage["cache_creation_input_tokens"] += ev.get("cache_creation") or 0
				usage["output_tokens"] += ev.get("output") or 0
				if ev_in >= COLD_SPIKE_THRESHOLD and ev_cr == 0:
					cold_spikes += 1
					cold_tokens += ev_in
				ctx = ev_in + ev_cr + (ev.get("cache_creation") or 0)
				if len(start_reqs) < START_REQUESTS:
					start_reqs.append([ev_in, ev_cr, ev.get("cache_creation") or 0, ev.get("output") or 0])
				peak, last = max(peak, ctx), ctx
				first = first or ctx
				model = ev.get("model") or model
				effort = ev.get("effort") or ev.get("reasoning_effort") or ""
				for cname, cargs in ev.get("tool_uses") or []:
					if cname == "Read":
						reads[_read_key(cargs)] += 1
					if cname == "Agent":
						brief_chars += len(str((cargs or {}).get("prompt") or ""))
			elif ek == "tool_use_only":
				cname, cargs = ev.get("tool"), ev.get("args") or {}
				if cname == "Read":
					reads[_read_key(cargs)] += 1
				if cname == "Agent":
					brief_chars += len(str(cargs.get("prompt") or ""))
			elif ek == "tool_result":
				cname = ev.get("tool") or "?"
				summ = short(ev.get("args") or {})
				t_use = _ts(ev.get("t_use"))
				t_res = _ts(ts)
				sec = max(t_res - t_use, 0) if t_use is not None and t_res is not None else 0
				results.append((req_index, ev.get("chars") or 0, cname, summ, sec, t_res, model))
	else:
		for line in _transcript_lines(path):
			try:
				r = json.loads(line)
			except ValueError:
				continue
			if not isinstance(r, dict):
				continue
			ts = r.get("timestamp")
			timing.observe(ts, r.get("type"))
			m = r.get("message") or {}
			if r.get("type") == "assistant":
				mid = m.get("id")
				u = m.get("usage")
				if u and mid not in seen_ids:
					seen_ids.add(mid)
					req_index += 1
					for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"):
						usage[k] += u.get(k) or 0
					u_in = u.get("input_tokens") or 0
					u_cr = u.get("cache_read_input_tokens") or 0
					if u_in >= COLD_SPIKE_THRESHOLD and u_cr == 0:
						cold_spikes += 1
						cold_tokens += u_in
					ctx = u_in + u_cr + (u.get("cache_creation_input_tokens") or 0)
					if len(start_reqs) < START_REQUESTS:
						start_reqs.append([u_in, u_cr, u.get("cache_creation_input_tokens") or 0, u.get("output_tokens") or 0])
					peak, last = max(peak, ctx), ctx
					first = first or ctx
					model = m.get("model") or model
					effort = m.get("effort") or m.get("reasoning_effort") or ""
				for c in m.get("content") or []:
					if isinstance(c, dict) and c.get("type") == "tool_use":
						tools[c.get("id")] = (c.get("name"), short(c.get("input")), req_index, _ts(ts))
						if c.get("name") == "Read":
							reads[_read_key(c.get("input"))] += 1
						if c.get("name") == "Agent":
							brief_chars += len(str((c.get("input") or {}).get("prompt") or ""))
			elif r.get("type") == "user" and isinstance(m.get("content"), list):
				for c in m["content"]:
					if isinstance(c, dict) and c.get("type") == "tool_result":
						name, summ, _, t_use = tools.get(c.get("tool_use_id"), ("?", "", 0, None))
						n = result_len(c.get("content"))
						t_res = _ts(ts)
						sec = max(t_res - t_use, 0) if t_use is not None and t_res is not None else 0
						results.append((req_index, n, name, summ, sec, t_res, model))
	acts = defaultdict(lambda: [0, 0, 0, 0])	# 10.2.0: per activity: calls, result chars, cost weight, seconds
	targets = defaultdict(lambda: [0, 0, 0, 0])	# 10.2.0: per (tool, target)
	# Capture the result hour and model without storing additional tool inputs or outputs.
	activity_hours = {}
	for (ri, n, name, summ, sec, stamp, used_model) in results:
		later = max(req_index - ri, 1)
		pt = per_tool[name]
		pt[0] += 1
		pt[1] += n
		pt[2] += (n // 4) * later
		pt[3] += sec
		activity = classify(name, summ)
		hour = str(int(stamp // 3600) * 3600) if stamp is not None else "?"
		weights = activity_hours.setdefault(hour, {}).setdefault(used_model or "?", {})
		weights[activity] = weights.get(activity, 0) + (n // 4) * later
		for agg in (acts[activity], targets[(name, summ)]):
			agg[0] += 1
			agg[1] += n
			agg[2] += (n // 4) * later
			agg[3] += sec
		big.append((n // 4, later, name, summ))
	big.sort(reverse=True)
	total_in = usage["input_tokens"] + usage["cache_read_input_tokens"] + usage["cache_creation_input_tokens"]
	try:
		rel = os.path.relpath(path, PROJ) if os.path.abspath(path).startswith(os.path.abspath(PROJ)) else path
	except ValueError:
		rel = path
	if kind == "session" and model == "codex-auto-review":	# T80: the approval reviewer is not a session: counted as its own kind "review"
		kind = "review"
	return {
		"file": rel, "provider": prov, "kind": kind, "model": model, **timing.summary(),
		**({"effort": effort} if isinstance(effort, str) and effort else {}),
		"requests": req_index, "input": usage["input_tokens"], "cache_read": usage["cache_read_input_tokens"],
		"cache_creation": usage["cache_creation_input_tokens"], "output": usage["output_tokens"], "total_in": total_in,
		"peak_context": peak, "last_context": last, "base_context": first, "brief_chars": brief_chars,
		"tools": {k: {"calls": v[0], "result_tokens": v[1] // 4, "cost_weight": v[2], "seconds": v[3]} for k, v in per_tool.items()},
		"activity_hours": activity_hours,
		"activities": {k: {"calls": v[0], "result_tokens": v[1] // 4, "cost_weight": v[2], "seconds": v[3]} for k, v in acts.items()},
		"targets": [{"tool": k[0], "what": k[1], "calls": v[0], "result_tokens": v[1] // 4, "cost_weight": v[2], "seconds": v[3]}
		            for k, v in sorted(targets.items(), key=lambda kv: -kv[1][2])[:15]],
		"fresh": usage["input_tokens"] + usage["cache_creation_input_tokens"] + usage["output_tokens"],
		"cold_cache_spikes": cold_spikes, "cold_cache_tokens": cold_tokens,
		**({"start_requests": start_reqs} if kind == "session" else {}),	# main sessions only (context tuning)
		"biggest": [{"tokens": b[0], "later_requests": b[1], "tool": b[2], "what": b[3]} for b in big[:8]],
		"reread": {k: v for k, v in reads.items() if v > 1},
	}


def session_files(sid):
	"""List (path, kind) of a Claude session transcript and its sub-agent transcripts."""
	main = os.path.join(PROJ, sid + ".jsonl")
	out = [(main, "session")] if os.path.exists(main) else []
	for p in sorted(glob.glob(os.path.join(PROJ, sid, "subagents", "*.jsonl"))):
		kind = "agent"
		meta = p[:-6] + ".meta.json"
		try:
			with open(meta, encoding="utf-8") as mf:
				mj = json.load(mf)
			kind = "agent:" + (mj.get("description") or "")[:40] + ":" + (mj.get("model") or "")
		except Exception:
			pass
		out.append((p, kind))
	return out


def fmt(row):
	"""Format a ledger row as the multi-line text shown by `show` and `record`."""
	k = lambda n: f"{n/1000:,.0f}k"
	lines = [f"{row['kind'][:60]:60} {row['model']:18} req={row['requests']:4} in={k(row['total_in']):>8} (cache_read {k(row['cache_read'])}) "
	         f"out={k(row['output'])} base_ctx={k(row['base_context'])} peak_ctx={k(row['peak_context'])} {row['duration_s']//60} min"]
	tw = sorted(row["tools"].items(), key=lambda kv: -kv[1]["cost_weight"])[:6]
	lines.append("   tools by cost weight: " + ", ".join(f"{n} {v['calls']}x {k(v['result_tokens'])}/w{k(v['cost_weight'])}" for n, v in tw))
	for b in row["biggest"][:3]:
		lines.append(f"   big: {b['tokens']:>6} tok x{b['later_requests']:<4} {b['tool']}: {b['what']}")
	if row["reread"]:
		lines.append("   re-read: " + ", ".join(f"{p} x{n}" for p, n in list(row["reread"].items())[:5]))
	return "\n".join(lines)


def upsert(rows):
	"""Merge `rows` into the statistics ledger: rows with the same `file` replace the old ones, all other rows are kept."""
	with P.file_lock(LEDGER):	# read-modify-write: parallel recorders must not drop each other's rows
		old = []
		if os.path.exists(LEDGER):
			with open(LEDGER, encoding="utf-8", errors="replace") as f:
				for l in f:
					try:
						old.append(json.loads(l))
					except ValueError:
						pass
		keys = {r["file"] for r in rows}
		old = [o for o in old if o.get("file") not in keys] + rows
		P.write_atomic(LEDGER, "".join(json.dumps(o) + "\n" for o in old))	# 10.8.1: unique tmp (parallel runs shared "<ledger>.tmp") + replace_retry


def _read_rows():
	"""All rows of the statistics ledger (empty when it does not exist); unparsable lines are skipped."""
	rows = []
	if os.path.exists(LEDGER):
		with open(LEDGER, encoding="utf-8", errors="replace") as f:
			for l in f:
				try:
					rows.append(json.loads(l))
				except ValueError:
					pass
	return rows


def summary(days):
	"""Print where the tokens go over the ledger (optionally only the last DAYS days): tools, biggest results, heaviest agents."""
	rows = _read_rows()
	if days:
		cut = time.strftime("%Y-%m-%dT%H:%M", time.localtime(time.time() - days * 86400))
		rows = [r for r in rows if r.get("start", "") >= cut]
	if not rows:
		print("ledger empty:", LEDGER); return
	tot = Counter(); tw = defaultdict(Counter); files = Counter()
	for r in rows:
		if r["kind"] == "session" and r.get("model") == "codex-auto-review":	# rows recorded before T80
			r = dict(r, kind="review")
		grp = "session" if r["kind"] == "session" else ("review" if r["kind"] == "review" else "agent")
		tot[grp + "_in"] += r["total_in"]; tot[grp + "_out"] += r["output"]; tot[grp + "_n"] += 1
		for n, v in r["tools"].items():
			tw[n]["calls"] += v["calls"]; tw[n]["result_tokens"] += v["result_tokens"]; tw[n]["cost_weight"] += v["cost_weight"]
		for b in r["biggest"]:
			files[(b["tool"], b["what"][:70])] += b["tokens"]
	k = lambda n: f"{n/1e6:,.2f}M"
	print(f"transcripts {len(rows)}: sessions {tot['session_n']} in {k(tot['session_in'])} out {k(tot['session_out'])}; "
	      f"agents {tot['agent_n']} in {k(tot['agent_in'])} out {k(tot['agent_out'])}"
	      + (f"; approval reviews {tot['review_n']} (not counted as sessions)" if tot['review_n'] else ""))
	print("tools by cost weight (result tokens x later requests):")
	for n, v in sorted(tw.items(), key=lambda kv: -kv[1]["cost_weight"])[:12]:
		print(f"  {n:28} calls {v['calls']:6} result {v['result_tokens']/1000:8,.0f}k  weight {v['cost_weight']/1e6:8,.1f}M")
	print("biggest results (summed per tool+target over all transcripts):")
	for (t, w), n in files.most_common(10):
		print(f"  {n:>7} tok  {t}: {w}")
	print("heaviest agents (input tokens):")
	for r in sorted([r for r in rows if r["kind"] not in ("session", "review")], key=lambda r: -r["total_in"])[:8]:
		print(f"  {r['total_in']/1000:8,.0f}k req {r['requests']:4} base {r.get('base_context',0)/1000:4,.0f}k peak {r['peak_context']/1000:5,.0f}k  {r['kind'][:70]}")
	base = [r.get("base_context", 0) for r in rows if r.get("base_context")]
	if base:
		print(f"base context (first request): avg {sum(base)/len(base)/1000:,.0f}k over {len(base)} transcripts; "
		      f"x requests = {sum(r.get('base_context',0)*r['requests'] for r in rows)/1e6:,.1f}M of {sum(r['total_in'] for r in rows)/1e6:,.1f}M input")


def all_sessions(provider=None):
	"""All discovered sessions of the project, newest first, optionally for one provider."""
	return P.discover_sessions(CWD, provider=provider)


def newest_session(provider=None):
	"""The newest discovered session, or None."""
	ss = all_sessions(provider=provider)
	return ss[0] if ss else None


def collect_sessions(sess_list, echo):
	"""Analyse every transcript of the given sessions and return their ledger rows (printed when `echo`)."""
	rows = []
	for s in sess_list:
		for p, kind in s["files"]:
			row = analyse(p, kind, provider=s["provider"])
			row["session"] = s["sid"]
			rows.append(row)
			if echo:
				print(fmt(row))
	return rows


def collect(sids, echo):
	"""Backward-compatible helper taking Claude session id strings."""
	rows = []
	for sid in sids:
		for p, kind in session_files(sid):
			row = analyse(p, kind, provider="claude")
			row["session"] = sid
			rows.append(row)
			if echo:
				print(fmt(row))
	return rows


def brief(provider=None):
	"""Record the newest session with its sub-agents and print the three summary lines."""
	s = newest_session(provider=provider)
	if not s:
		print("stats: no transcript found (checked Claude, Gemini/Antigravity, GPT/Codex)")
		return
	sid = s["sid"]
	rows = collect_sessions([s], False)
	upsert(rows)
	k = lambda n: f"{n/1000:,.0f}k"
	ses = [r for r in rows if r["kind"] == "session"]
	ags = [r for r in rows if r["kind"] not in ("session", "review")]
	if ses:
		r = ses[0]
		extra = f" [{r.get('provider')}:{r['model']}]" if r.get("provider") and r.get("provider") != "claude" else ""
		print(f"stats: session {sid[:8]} req={r['requests']} in={k(r['total_in'])} out={k(r['output'])} base_ctx={k(r['base_context'])} peak_ctx={k(r['peak_context'])}{extra}")
	if ags:
		big = max(ags, key=lambda r: r["peak_context"])
		print(f"stats: {len(ags)} agent(s) in={k(sum(r['total_in'] for r in ags))}; largest peak {k(big['peak_context'])} ({big['kind'][:40]})"
		      + ("; OVER 150k: " + str(sum(1 for r in ags if r['peak_context'] > 150000)) if any(r['peak_context'] > 150000 for r in ags) else ""))
	tw = Counter()
	for r in rows:
		for n, v in r["tools"].items():
			tw[n] += v["cost_weight"]
	if tw:
		print("stats: tool cost weight (result tokens x later requests): " + ", ".join(f"{n} {v/1e6:,.1f}M" for n, v in tw.most_common(3)) + f"  -> {LEDGER}")


def agent_tokens(key):
	"""Print "<fresh tokens> <model>" of the newest sub-agent row whose file name or kind contains KEY; nothing when unknown."""
	rows = _read_rows()
	key = key.lower()
	best = None
	for r in rows:
		if r["kind"] == "session":
			continue
		base = os.path.basename(r["file"]).lower()
		if key in base or key in r["kind"].lower():
			if not best or r.get("start", "") > best.get("start", ""):
				best = r
	if best:
		# fresh tokens: input + cache creation + output (cache reads are re-reads of context, not new tokens)
		print(f"{best['input'] + best['cache_creation'] + best['output']} {best['model']}")


def main():
	"""Command line entry point (brief, show, record, summary, agent-tokens, backfill)."""
	try:
		sys.stdout.reconfigure(encoding="utf-8", errors="replace")
	except Exception:
		pass
	a = list(sys.argv[1:])
	prov = None
	if "--provider" in a:
		idx = a.index("--provider")
		if idx + 1 < len(a):
			prov = a[idx + 1].lower()
			if prov == "all":
				prov = None
			del a[idx:idx + 2]
	cmd = a[0] if a else "show"
	if cmd == "summary":
		summary(int(a[a.index("--days") + 1]) if "--days" in a else 0); return
	if cmd == "brief":
		brief(provider=prov); return
	if cmd == "agent-tokens" and len(a) > 1:
		agent_tokens(a[1]); return
	if cmd == "backfill":
		ss = all_sessions(provider=prov)
		if not ss:
			print("no transcript found (checked Claude, Gemini/Antigravity, GPT/Codex)"); return
		rows = collect_sessions(ss, False)
		upsert(rows)
		n_sess = sum(1 for r in rows if r["kind"] == "session")
		n_ag = len(rows) - n_sess - sum(1 for r in rows if r["kind"] == "review")
		print(f"backfilled {len(rows)} transcript(s) ({n_sess} session(s), {n_ag} agent(s)) across {len(ss)} session(s) -> {LEDGER}")
		return
	if cmd not in ("show", "record"):
		print(__doc__); sys.exit(1)
	ss = all_sessions(provider=prov)
	if len(a) > 1 and a[1] == "--all":
		picked = ss
	elif len(a) > 1:
		target = a[1]
		picked = [s for s in ss if s["sid"] == target or s["sid"].startswith(target)]
		if not picked and os.path.isfile(target):
			picked = [{"provider": prov, "sid": os.path.splitext(os.path.basename(target))[0], "main_path": target, "mtime": 0, "files": [(target, "session")]}]
	else:
		picked = ss[:1]
	if not picked:
		print("no transcript found (checked Claude, Gemini/Antigravity, GPT/Codex)"); return
	rows = collect_sessions(picked, len(picked) == 1)
	if cmd == "record":
		upsert(rows)
		print(f"recorded {len(rows)} transcript(s) of {len(picked)} session(s) -> {LEDGER}")


if __name__ == "__main__":
	main()
