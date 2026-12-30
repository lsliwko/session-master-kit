#!/usr/bin/env python3
"""Token + tool statistics of sessions and their sub-agents, read from the transcripts.
Per-row "activities" (tool calls classified by DEFAULT_ACTIVITIES / config "report"), "targets" (top 15 tool+target by cost
weight), "fresh" tokens and seconds per tool call (tool_use -> tool_result); read by `master.py report`.

Usage (project root; normally through `master.py stats`):
  session-stats.py brief                       record the newest session + its sub-agents and print 3 summary lines
  session-stats.py show [SESSION_ID]           one session (default: newest) + its sub-agents, nothing written
  session-stats.py record [SESSION_ID|--all]   update changed transcripts across sessions, or refresh the selected sessions
  session-stats.py summary [--days N]          where the tokens go, over the whole ledger (tools, files, agents)
  session-stats.py daily [--days N] [--peak T] one cost line per UTC day (default 7 days): fresh tokens by job kind and provider, Opus share,
                                               agents whose peak context went over T (default 150000)
  session-stats.py agent-tokens AGENT          tokens of one sub-agent from the ledger: "<tokens> <model>" (AGENT = agent id or a word of its
                                               description); prints nothing when unknown
Ledger: <state dir>/session-stats.jsonl; state dir = $CLAUDE_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name>
(the same folder master.py uses). One row per transcript (session or sub-agent); rerun replaces the row.
Transcripts: $CLAUDE_TRANSCRIPTS_DIR, else ($CLAUDE_CONFIG_DIR or ~/.claude)/projects/<project path with every non-alphanumeric char -> "-">.

Per transcript: API requests (deduped by message id), input / cache_read / cache_creation / output tokens, peak + last context,
model, duration; tool calls per tool with the size of what they returned (chars/4 ~ tokens: that is what lands in context and is
re-read on later requests until compaction); the biggest results; files Read more than once; sub-agent briefs' size; for main sessions the
tokens of the first 20 requests ("start_requests": [input, cache_read, cache_creation, output] each; the warm-up cost used by
`context-tune`).
"cost weight" = estimated result tokens x later requests before the next compaction (or transcript end).
Rows without "cost_weight_basis" use the legacy, whole-transcript formula.
"""
import json, os, re, sys, time
from collections import Counter, defaultdict
from smk.base.errors import KitError
from smk.base import timefmt
from smk.usage import cache_ttl

try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
P = _KL.providers(KIT_DIR)


def find_project():
	"""Return the installed or discovered project from the shared provider registry."""
	return P.project_dir(KIT_DIR)


def _state_dir_config(project):
	"""Config "state_dir" (session-master-kit/session-master-config.json wins over .claude/session-master-config.json), else None."""
	v = P.load_config(project, KIT_DIR).get("state_dir")
	return os.path.join(project, os.path.expanduser(v)) if v else None


def _config(project):
	"""Merged config (.claude/session-master-config.json, then session-master-kit/session-master-config.json; later keys win)."""
	return P.load_config(project, KIT_DIR)


DOC_EXTENSIONS = r"(?:md|txt|rst|adoc|html?)"
CODE_EXTENSIONS = (r"(?:java|kt|scala|py|js|mjs|ts|tsx|jsx|go|rs|c|cc|cpp|h|hpp|cs|swift|m|rb|php|sh|"
                   r"xml|json|ya?ml|toml|gradle|properties|sql|css)")
_SHELL_WORD = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s"';&|<>]+)"""
_SHELL_PATH = r"""(?:[^\s"';&|<>]*[/\\])?"""
_SHELL_PREFIX = (r"^\s*(?:cd\s+" + _SHELL_WORD + r"\s*(?:&&|;)\s*)?(?:command\s+|env\s+)?"
                 r"(?:\w+=" + _SHELL_WORD + r"\s+)*(?:nice\s+(?:-n\s+\d+\s+)?)?")
_SHELL_START = _SHELL_PREFIX + _SHELL_PATH
_SHELL_SCRIPT = _SHELL_START + r"(?:(?:python(?:3(?:\.\d+)?)?|bash|sh)(?:\s+-\S+)*\s+" + _SHELL_PATH + r")?"
_SHELL_READ = (_SHELL_START + r"(?:cat|head|tail|sed|awk)"
               r"(?![^;&|<>]*\s(?:-i\S*|--in-place(?:=\S*)?)(?=\s|$))"
               r"\s+(?:" + _SHELL_WORD + r"\s+)*?")
_SHELL_ARG_END = r"(?=$|[\s;&|<>])"


def _shell_read(extensions):
	"""Match a simple shell reader with a bare or quoted filename of a known type."""
	return _SHELL_READ + (r"""(?:"[^"\n]*\.{ext}"|'[^'\n]*\.{ext}'|[^\s"';&|<>]*\.{ext})"""
	                      .format(ext=extensions)) + _SHELL_ARG_END


# Activity of a tool call = the first rule that matches (tools: tool names; tools_match: regex on the tool name; match: regex on
# the call summary = file path / command / pattern, case-insensitive). Config "report": {"activities": [...]} replaces these rules,
# "activities_add": [...] puts rules in front of them. No rule matches -> "other".
DEFAULT_ACTIVITIES = [
	{"name": "agent spawning", "tools": ["Agent", "Task", "SendMessage", "TaskStop"]},
	{"name": "waiting/monitoring", "tools": ["Monitor", "TaskOutput", "BashOutput", "KillShell"]},
	{"name": "waiting/monitoring", "tools": ["Bash"], "full_command": True, "match": _SHELL_START + r"tail\s+(?:" + _SHELL_WORD
	 + r"\s+)*?(?:-\w*f\w*|--follow(?:=\w+)?)(?=\s|$)"},
	{"name": "task tracking", "tools": ["Bash"], "full_command": True, "match": _SHELL_SCRIPT +
	 r"(?:master\.py|kit_cli\.py|session-(?:stats|procs)\.py|task-trace\.py|agent-messages\.py)(?=\s|$)"},
	{"name": "git", "tools": ["Bash"], "full_command": True, "match": _SHELL_START + r"git\s+"
	 r"(?:(?:-C|-c|--git-dir|--work-tree)(?:\s+|=)" + _SHELL_WORD + r"\s+|--(?:no-pager|no-optional-locks)\s+)*"
	 r"(?:(?:status|diff|log|show|rev-parse|rev-list|ls-files|ls-tree|grep|blame|shortlog|describe|merge-base|cat-file|for-each-ref|show-ref)"
	 + _SHELL_ARG_END + r"|(?:branch|tag|remote)\s*$|branch\s+--(?:list|show-current)\b|tag\s+(?:-l|--list)\b|remote\s+-v\s*$)"},
	{"name": "reading docs", "tools": ["Bash"], "full_command": True,
	 "match": _shell_read(DOC_EXTENSIONS) + "|" + _SHELL_SCRIPT + r"doc-search(?:\.py)?(?=\s|$)"},
	{"name": "reading code", "tools": ["Bash"], "full_command": True, "match": _shell_read(CODE_EXTENSIONS)},
	{"name": "waiting/monitoring", "tools": ["Bash"], "match": r"\b(sleep|proc-wait|wait|watch|pgrep|status-all|procs|ps)\b"},
	{"name": "compile/test runs", "tools": ["Bash"], "match": r"\b(compile|javac|gradle|gradlew|mvn|ant|make|cmake|pytest|unittest|junit|"
	                                                           r"tests?|build|tsc|cargo|npm\s+(run|test|ci)|yarn|go\s+(build|test))\b"},
	{"name": "image work", "match": r"\.(png|jpe?g|gif|webp|bmp|tiff?)\b|screenshot|\b(sips|magick|convert|ffmpeg|img)\b"},
	{"name": "image work", "tools_match": r"screenshot|image"},
	{"name": "editing", "tools": ["Edit", "Write", "MultiEdit", "NotebookEdit"]},
	{"name": "reading docs", "tools": ["Read", "Grep", "Glob"], "match": r"\." + DOC_EXTENSIONS + r"\b|doc-search"},
	{"name": "reading code", "tools": ["Read"], "match": r"\." + CODE_EXTENSIONS + r"\b"},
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
			            re.compile(r["match"], re.I) if r.get("match") else None, r.get("full_command") is True))
		except (re.error, TypeError):
			continue
	return out


def classify(tool, summary, rules=None):
	"""Return the first matching activity, using the display summary unless a shell rule needs the full command."""
	full = summary or ""
	summary = full[:90]
	for name, tools, tm, m, full_command in (ACTIVITY_RULES if rules is None else rules):
		if tools and tool not in tools:
			continue
		if tm and not tm.search(tool or ""):
			continue
		if m and not m.search(full if full_command and tool == "Bash" else summary):
			continue
		return name
	return "other"


CWD = find_project()
PROJECTS = P.project_registry(KIT_DIR, _config(CWD))
ACTIVITY_RULES = activity_rules(_config(CWD))
STATE = P.env_state_dir() or _state_dir_config(CWD) or P.state_dir(CWD)
LEDGER = os.path.join(STATE, "session-stats.jsonl")
DAILY_PEAK = 150000	# `daily`: agents above this peak context should have been split into steps


def short(inp, limit=90):
	"""Summarize the main tool argument on one line, with no truncation when LIMIT is None."""
	if not isinstance(inp, dict):
		return ""
	for k in ("file_path", "command", "pattern", "query", "url", "description", "prompt", "skill", "to"):
		if k in inp and inp[k]:
			v = P.PC.strip_root(str(inp[k]), CWD).replace("\n", " ")
			return v[:limit]
	return json.dumps(inp)[:limit]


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
RESTART_REQUESTS = 10	# same for the first requests after a compaction ("restarts")
MAX_RESTARTS = 5	# newest compactions kept per transcript in "restarts"
COST_WEIGHT_BASIS = "until_compaction"


def _large_context_drop(previous, current):
	"""Infer a compaction from a drop of at least 20k tokens and 40% of the previous known context."""
	return 0 < current <= previous - 20000 and current * 5 <= previous * 3


def _ts(s):
	"""Transcript timestamps require seconds."""
	return timefmt.parse_utc(s) if isinstance(s, str) and len(s) >= 19 else None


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
		started = timefmt.format_utc(self.first, "%Y-%m-%dT%H:%M:%S") if self.first is not None else ""
		start = started[:16]
		span = self.last - self.first if start else 0
		active, basis = None, ""
		if not self.incomplete and (self.complete or self.turn_start is not None) and span > 0:
			active, basis = self.turn_seconds, "turns"
			if self.turn_start is not None:
				active += self.last - self.turn_start
				basis = "partial"
		elif self.short_gaps > 0:
			active, basis = self.short_gaps, "estimate"
		return {"start": start, "started": started, "duration_s": int(span), "active_s": int(active) if active is not None else None,
		        "active_basis": basis}


def analyse(path, kind, provider=None):
	"""Summarize PATH, using explicit compactions or inferred context drops to bound tool result weights."""
	fmt = P.detect_transcript_format(path)
	prov = provider or P.provider_id_of_format(fmt)
	usage = Counter()
	peak = last = first = 0
	model = ""
	effort = ""
	timing = _SessionTiming()
	per_tool = defaultdict(lambda: [0, 0, 0, 0])  # calls, result chars, cost weight, seconds (10.2.0: tool_use -> tool_result)
	big, reads = [], Counter()
	req_index = 0
	results = []  # (request index at result, chars, name, summary, activity, sec, timestamp, model)
	compactions, inferred = [], []  # (number of preceding results, number of preceding requests)
	previous_context = 0
	grown = 0  # context added by requests, without the drops at compactions
	restarts = []  # one list per compaction: [input, cache_read, cache_creation, output] of the first RESTART_REQUESTS requests after it
	compacted = False  # an explicit compaction event since the last request
	brief_chars = 0
	cold_spikes = 0
	cold_tokens = 0
	start_reqs = []  # [input, cache_read, cache_creation, output] of the first START_REQUESTS requests
	writes_1h = 0  # the part of cache_creation written for one hour
	pauses, last_ts = [0, 0, 0], None  # cache_ttl.pause: count, re-usable tokens, written again
	extra = {}  # model -> what its requests cost above or below list price (price_extra_usd)
	by_model = {}  # model -> its tokens, which the row's totals hold too
	priced = ""  # the model of the last request that can have a list price: the row's model

	for ev in P.parse_transcript(fmt, path, include_timing=True):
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
			writes_1h += ev.get("cache_creation_1h") or 0
			if ev_in >= COLD_SPIKE_THRESHOLD and ev_cr == 0:
				cold_spikes += 1
				cold_tokens += ev_in
			ctx = ev_in + ev_cr + (ev.get("cache_creation") or 0)
			if _large_context_drop(previous_context, ctx):
				inferred.append((len(results), req_index - 1))
				compacted = True
			compacted_now = compacted
			if compacted and previous_context:
				restarts = restarts[1 - MAX_RESTARTS:] + [[]]
			elif previous_context:
				grown += ctx - previous_context
			compacted = False
			stamp = _ts(ts)
			gap = None if stamp is None or last_ts is None else stamp - last_ts
			found = None if compacted_now else cache_ttl.pause(gap, previous_context, ctx, ev.get("cache_creation") or 0)
			if found:
				pauses = [pauses[0] + 1, pauses[1] + found[0], pauses[2] + found[1]]
			last_ts = stamp
			previous_context = ctx
			tokens = [ev_in, ev_cr, ev.get("cache_creation") or 0, ev.get("output") or 0]
			if len(start_reqs) < START_REQUESTS:
				start_reqs.append(tokens)
			if restarts and len(restarts[-1]) < RESTART_REQUESTS:
				restarts[-1].append(tokens)
			peak, last = max(peak, ctx), ctx
			first = first or ctx
			model = ev.get("model") or model
			if ev.get("price_extra"):
				extra[model] = P.add_price_extra(extra.get(model), ev["price_extra"])
			by_model[model] = P.add_price_extra(by_model.get(model), tokens + [ev.get("cache_creation_1h") or 0])
			if not P.unlisted(model):
				priced = model
			effort = ev.get("effort") or ev.get("reasoning_effort") or ""
			for cname, cargs in ev.get("tool_uses") or []:
				if cname == "Read":
					reads[_read_key(cargs)] += 1
				if cname == "Agent":
					brief_chars += len(str((cargs or {}).get("prompt") or ""))
		elif ek == "compaction":
			compactions.append((len(results), req_index))
			compacted = True
		elif ek == "tool_use_only":
			cname, cargs = ev.get("tool"), ev.get("args") or {}
			if cname == "Read":
				reads[_read_key(cargs)] += 1
			if cname == "Agent":
				brief_chars += len(str((cargs if isinstance(cargs, dict) else {}).get("prompt") or ""))
		elif ek == "tool_result":
			cname = ev.get("tool") or "?"
			summ = short(ev.get("args") or {}, None if cname == "Bash" else 90)
			t_use = _ts(ev.get("t_use"))
			t_res = _ts(ts)
			sec = max(t_res - t_use, 0) if t_use is not None and t_res is not None else 0
			results.append((req_index, ev.get("chars") or 0, cname, summ[:90], classify(cname, summ), sec, t_res, model))
	acts = defaultdict(lambda: [0, 0, 0, 0])	# 10.2.0: per activity: calls, result chars, cost weight, seconds
	targets = defaultdict(lambda: [0, 0, 0, 0])	# 10.2.0: per (tool, target)
	# Capture the result hour and model without storing additional tool inputs or outputs.
	activity_hours = {}
	ends = iter((compactions or inferred) + [(len(results), req_index)])
	end_result, end_request = next(ends)
	for index, (ri, n, name, summ, activity, sec, stamp, used_model) in enumerate(results):
		while index == end_result:
			end_result, end_request = next(ends)
		later = end_request - ri
		pt = per_tool[name]
		pt[0] += 1
		pt[1] += n
		pt[2] += (n // 4) * later
		pt[3] += sec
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
	priced = priced or model
	unlisted = {m: t for m, t in by_model.items() if P.unlisted(m)}
	other = {m: t for m, t in by_model.items() if m and m != priced and m not in unlisted}	# priced, but not at the row's rates
	total_in = usage["input_tokens"] + usage["cache_read_input_tokens"] + usage["cache_creation_input_tokens"]
	if kind == "session" and priced in P.review_models():	# T80: the approval reviewer is not a session: counted as its own kind "review"
		kind = "review"
	return {
		"file": _ledger_file(path), "provider": prov, "kind": kind, "model": priced, **timing.summary(),
		**({"effort": effort} if isinstance(effort, str) and effort else {}),
		**({"cache_creation_1h": writes_1h} if writes_1h else {}), **({"price_extra": extra} if extra else {}),
		**({"price_unlisted": unlisted} if unlisted else {}), **({"price_other": other} if other else {}),
		**({"cache_pauses": pauses} if usage["cache_creation_input_tokens"] else {}),
		"requests": req_index, "input": usage["input_tokens"], "cache_read": usage["cache_read_input_tokens"],
		"cache_creation": usage["cache_creation_input_tokens"], "output": usage["output_tokens"], "total_in": total_in,
		"peak_context": peak, "last_context": last, "base_context": first, "brief_chars": brief_chars,
		"cost_weight_basis": COST_WEIGHT_BASIS,
		"tools": {k: {"calls": v[0], "result_tokens": v[1] // 4, "cost_weight": v[2], "seconds": v[3]} for k, v in per_tool.items()},
		"activity_hours": activity_hours,
		"activities": {k: {"calls": v[0], "result_tokens": v[1] // 4, "cost_weight": v[2], "seconds": v[3]} for k, v in acts.items()},
		"targets": [{"tool": k[0], "what": k[1], "calls": v[0], "result_tokens": v[1] // 4, "cost_weight": v[2], "seconds": v[3]}
		            for k, v in sorted(targets.items(), key=lambda kv: -kv[1][2])[:15]],
		"fresh": usage["input_tokens"] + usage["cache_creation_input_tokens"] + usage["output_tokens"],
		"cold_cache_spikes": cold_spikes, "cold_cache_tokens": cold_tokens,
		"start_requests": start_reqs, "grown": max(grown, 0), **({"restarts": restarts} if restarts else {}),	# context tuning
		"biggest": [{"tokens": b[0], "later_requests": b[1], "tool": b[2], "what": b[3]} for b in big[:8]],
		"reread": {k: v for k, v in reads.items() if v > 1},
	}


def session_files(sid):
	"""List (path, kind) of the session SID and its sub-agents in the transcript folder of this project."""
	return [entry for prov in P.iter_providers() for entry in prov.session_files(CWD, sid)]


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


def _transcript_folders():
	"""The absolute transcript folders of this project, one per provider which has one."""
	return [os.path.abspath(d) for d in (p.transcript_dir(CWD) for p in P.iter_providers()) if d]


def _ledger_file(path):
	"""Use the same file name for change detection and ledger updates: relative to the transcript folder PATH is in. Where the name of an
	earlier folder begins like that folder ("logs" beside "log"), it is `../logs/...`, so the files of both keep names of their own."""
	try:
		path, folders = os.path.abspath(path), _transcript_folders()
		if any(path.startswith(os.path.join(d, "")) for d in folders):
			return os.path.relpath(path, next(d for d in folders if path.startswith(d)))
	except ValueError:
		pass
	return path


def _present_name(file):
	"""The name `_ledger_file` gives now to a transcript which was saved as `../NAME-more/...`: a folder beside a transcript folder whose
	name begins like it was named from that one."""
	if isinstance(file, str) and file.startswith(".."):
		for folder in _transcript_folders():
			path = os.path.abspath(os.path.join(folder, file))
			if path.startswith(folder):
				return _ledger_file(path)
	return file


def _transcript_key(row):
	"""Identical relative transcript names in different roots are distinct."""
	file = _present_name(row.get("file"))
	return (row.get("project_id", "home"), file) if PROJECTS else file


def _by_transcript(rows, value=None):
	"""{transcript key: {provider: row, or VALUE}} of ROWS."""
	out = {}
	for row in rows:
		out.setdefault(_transcript_key(row), {})[row.get("provider")] = value or row
	return out


def _of_transcript(index, row):
	"""What INDEX (_by_transcript) holds for the transcript of ROW, or None. Two providers can have files of one name; a row without a provider
	is of any."""
	found, provider = index.get(_transcript_key(row)) or {}, row.get("provider")
	return found.get(provider) or found.get(None) or (None if provider else next(iter(found.values()), None))


def _archived_files():
	"""The transcript files whose rows `archive-state` moved into archive/session-stats-*.jsonl (they are not recorded again)."""
	d = os.path.join(STATE, "archive")
	names = [n for n in os.listdir(d) if n.startswith("session-stats-") and n.endswith(".jsonl")] if os.path.isdir(d) else []
	return _by_transcript((r for n in names for r in P.PC.state_files().read_rows(os.path.join(d, n))), True)


def _older_sample(row, saved):
	"""True when ROW was read from a shorter, not newer transcript than the SAVED row: a slower collector that writes last."""
	try:
		return saved["size"] > row["size"] and saved["mtime_ns"] >= row["mtime_ns"]
	except (KeyError, TypeError):
		return False


def upsert(rows):
	"""Merge `rows` into the statistics ledger: rows with the same `file` replace the old ones, all other rows and damaged lines are kept."""
	sf = P.PC.state_files()
	with sf.locked(LEDGER):	# read-modify-write: parallel recorders must not drop each other's rows
		lines = sf.read_jsonl(LEDGER, sf.is_object)
		old = [o for _, o, _ in lines if o is not None]
		saved = _by_transcript(old)
		rows = [dict(r, schema=1) for r in rows if not _older_sample(r, _of_transcript(saved, r))]
		fresh, done = _by_transcript(rows), _archived_files()
		old = [o for o in old if not _of_transcript(fresh, o)] + [r for r in rows if not _of_transcript(done, r)]
		new = old + [raw for _, o, raw in lines if o is None]
		if new != [raw if o is None else o for _, o, raw in lines]:	# an unchanged ledger keeps its file: readers reuse what they read
			sf.rewrite_jsonl(LEDGER, new)


def _read_rows():
	"""All rows of the statistics ledger (empty when it does not exist); unparsable lines are skipped."""
	return [r for r in P.PC.state_files().read_rows(LEDGER) if r.get("kind") != "archive_rollup"]	# rollups of archived rows carry no per-tool data


def summary(days):
	"""Print where the tokens go over the ledger (optionally only the last DAYS days): tools, biggest results, heaviest agents."""
	rows = _read_rows()
	if days:
		cut = timefmt.format_utc(time.time() - days * 86400, "%Y-%m-%dT%H:%M")
		rows = [r for r in rows if r.get("start", "") >= cut]
	if not rows:
		print("ledger empty:", LEDGER); return
	tot = Counter(); tw = defaultdict(Counter); files = Counter()
	for r in rows:
		if r["kind"] == "session" and r.get("model") in P.review_models():	# rows recorded before T80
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
	print("tools by cost weight (result tokens x later requests before compaction):")
	legacy = sum("cost_weight_basis" not in r for r in rows)
	if legacy:
		print(f"  {legacy} transcript(s) still have legacy whole-transcript weights. Recompute with stats backfill.")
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
	if not PROJECTS:
		return P.discover_sessions(CWD, provider=provider)
	sessions = [dict(s, project_id=key) for key in PROJECTS.rows
	            for s in P.discover_sessions(PROJECTS.folder(key), provider=provider)]
	return sorted(sessions, key=lambda s: s["mtime"], reverse=True)


def newest_session(provider=None):
	"""The newest discovered session, or None."""
	ss = all_sessions(provider=provider)
	return ss[0] if ss else None


def _registry_jobs():
	"""{agent_id: registry entry} of the live (procs.json) and archived (archive/procs-*.jsonl) registry; the newest entry wins."""
	sf = P.PC.state_files()
	entries = []
	d = os.path.join(STATE, "archive")
	for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
		if n.startswith("procs-") and n.endswith(".jsonl"):
			entries.extend(sf.read_rows(os.path.join(d, n)))
	entries.extend(sf.read_json(os.path.join(STATE, "procs.json"), default=[], kind=list))
	return {e["agent_id"]: e for e in entries if isinstance(e, dict) and e.get("agent_id")}


def collect_sessions(sess_list, echo, changed_only=False):
	"""Analyse every transcript of the given sessions and return their ledger rows (printed when `echo`).
	15.0.0: a transcript whose id is a registry `agent_id` also gets "job" (registry agent name) and "job_kind" (job kind of `brief` / `agent-run`);
	"kind" stays the transcript kind (session, review, agent label)."""
	rows = []
	jobs = _registry_jobs()
	previous, archived = (_by_transcript(_read_rows()), _archived_files()) if changed_only else ({}, {})
	for s in sess_list:
		for p, kind in s["files"]:
			aid = P.transcript_agent_id(p) or os.path.splitext(os.path.basename(p))[0]
			job = jobs.get(aid) or {}
			project = job.get("project_id", "home") if PROJECTS and job else s.get("project_id", "home")
			try:
				stat = os.stat(p)	# sample before reading so an append during analysis stays visible
			except OSError:
				continue
			if changed_only:
				known = {"file": _ledger_file(p), "project_id": project, "provider": s["provider"]}
				old = _of_transcript(previous, known) or {}
				if _of_transcript(archived, known) or (old.get("size") == stat.st_size and old.get("mtime_ns") == stat.st_mtime_ns
				                       and old.get("job") == job.get("agent") and old.get("job_kind") == job.get("job_kind")):
					continue
			row = analyse(p, kind, provider=s["provider"])
			row.update(session=s["sid"], project_id=project, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
			if job.get("agent"):
				row["job"] = str(job["agent"])
			if job.get("job_kind"):
				row["job_kind"] = str(job["job_kind"])
			rows.append(row)
			if echo:
				print(fmt(row))
	return rows


def _group(row):
	"""Cost group of a ledger row: its job kind, else review / session / agent (agent = sub-agent without a registry kind)."""
	if row.get("job_kind"):
		return row["job_kind"]
	if row.get("kind") == "review" or (row.get("kind") == "session" and row.get("model") in P.review_models()):
		return "review"
	if row.get("kind") == "session":
		return "agent" if row.get("job") else "session"	# a separate agent process (`claude -p`) has a top-level transcript
	return "agent"


def daily(days, peak_limit):
	"""Print one cost line per UTC day of the last DAYS days: fresh tokens (input + cache creation + output) by job kind and provider,
	the share on Opus models and the agents whose peak context went over PEAK_LIMIT."""
	rows = _read_rows()
	cut = timefmt.format_utc(time.time() - days * 86400, "%Y-%m-%d")
	per_day = defaultdict(list)
	for r in rows:
		if r.get("start", "")[:10] >= cut:
			per_day[r["start"][:10]].append(r)
	if not per_day:
		print("daily: no ledger rows in the last %d day(s): %s" % (days, LEDGER)); return
	k = lambda n: f"{n/1e6:,.1f}M" if n >= 1e6 else (f"{n/1000:,.0f}k" if n >= 1000 else str(n))
	for d in sorted(per_day):
		by_kind, by_prov = Counter(), Counter()
		total = opus = 0
		agents = over = 0
		for r in per_day[d]:
			fresh = r.get("fresh", r.get("input", 0) + r.get("cache_creation", 0) + r.get("output", 0))
			g = _group(r)
			by_kind[g] += fresh
			by_prov[r.get("provider") or "?"] += fresh
			total += fresh
			opus += fresh if "opus" in str(r.get("model", "")).lower() else 0
			if g not in ("session", "review"):
				agents += 1
				over += r.get("peak_context", 0) > peak_limit
		print(f"{d} fresh {k(total)}; kind: " + ", ".join(f"{n} {k(v)}" for n, v in by_kind.most_common(6))
		      + "; provider: " + ", ".join(f"{n} {k(v)}" for n, v in by_prov.most_common(3))
		      + f"; opus {100 * opus // total if total else 0} %; agents over {k(peak_limit)} peak {over}/{agents}")


def collect(sids, echo):
	"""Backward-compatible helper taking Claude session id strings."""
	rows = []
	for sid in sids:
		for p, kind in session_files(sid):
			row = analyse(p, kind)	# provider from the transcript format
			row["session"] = sid
			rows.append(row)
			if echo:
				print(fmt(row))
	return rows


def _checked():
	"""Return "no transcript found (checked <labels of the providers with transcripts>)"."""
	return "no transcript found (checked %s)" % ", ".join(p.LABEL or p.NAME for p in P.iter_providers() if p.TRANSCRIPT_FORMATS)


def brief(provider=None):
	"""Record the newest session with its sub-agents and print the three summary lines."""
	s = newest_session(provider=provider)
	if not s:
		print("stats: " + _checked())
		return
	sid = s["sid"]
	rows = collect_sessions([s], False)
	upsert(rows)
	k = lambda n: f"{n/1000:,.0f}k"
	ses = [r for r in rows if r["kind"] == "session"]
	ags = [r for r in rows if r["kind"] not in ("session", "review")]
	if ses:
		r = ses[0]
		extra = f" [{r.get('provider')}:{r['model']}]" if r.get("provider") and r.get("provider") != P.DEFAULT_PROVIDER else ""
		print(f"stats: session {sid[:8]} req={r['requests']} in={k(r['total_in'])} out={k(r['output'])} base_ctx={k(r['base_context'])} peak_ctx={k(r['peak_context'])}{extra}")
	if ags:
		big = max(ags, key=lambda r: r["peak_context"])
		over = sum(1 for r in ags if r["peak_context"] > P.AGENT_CAP)
		print(f"stats: {len(ags)} agent(s) in={k(sum(r['total_in'] for r in ags))}; largest peak {k(big['peak_context'])} ({big['kind'][:40]})"
		      + ("; OVER %s: %d" % (k(P.AGENT_CAP), over) if over else ""))
	tw = Counter()
	for r in rows:
		for n, v in r["tools"].items():
			tw[n] += v["cost_weight"]
	if tw:
		print("stats: tool cost weight (result tokens x later requests before compaction): " + ", ".join(f"{n} {v/1e6:,.1f}M" for n, v in tw.most_common(3)) + f"  -> {LEDGER}")


def _job_project(job):
	"""The selected project, else the one of the newest registration of JOB; None when nothing says it."""
	if PROJECTS and PROJECTS.selected:
		return PROJECTS.selected
	rows = P.PC.state_files().read_json(os.path.join(STATE, "procs.json"), default=[], kind=list)
	named = [e for e in rows if isinstance(e, dict) and str(e.get("agent")).lower() == job]
	return max(named, key=lambda e: str(e.get("added"))).get("project_id", "home") if named else None


def agent_tokens(key):
	"""Print "<fresh tokens> <model>" of the newest agent row of KEY; nothing when unknown. An exact agent id, session id or job name
	beats every part of a name; a session (an agent program) counts only by the exact id or job, never the master's."""
	rows = _read_rows()
	key = key.lower()
	project = _job_project(key)
	lock = P.PC.state_files().read_json(os.path.join(STATE, "master.json"), default={}, kind=dict)
	owner = str(lock.get("thread_id") or lock.get("session_id") or "")
	best = None
	task_key = re.compile(r"(?<![a-z0-9])%s(?!\d)" % re.escape(key)) if re.fullmatch(r"t\d+", key) else None	# "t1" must not match "t14"
	for r in rows:
		base = os.path.basename(r["file"]).lower()
		mine = project in (None, r.get("project_id", "home"))
		exact = str(r.get("job") or "").lower() == key and mine
		if r["kind"] == "session":
			sid = str(r.get("session") or "").lower()
			exact = not P.is_session_key(str(r.get("session") or ""), owner) and sid != str(lock.get("session_id")).lower() and (exact or sid == key)
			hit = exact
		else:
			exact = exact or key in (os.path.splitext(base)[0], P.transcript_agent_id(base).lower())
			if task_key:
				hit = exact or mine and (task_key.search(base) or task_key.search(r["kind"].lower()))
			else:
				hit = exact or mine and (key in base or key in r["kind"].lower())
		if hit:
			order = (exact, r.get("started") or r.get("start", ""))	# the same time: the later row
			if not best or order >= best[0]:
				best = order, r
	if best:
		r = best[1]
		# fresh tokens: input + cache creation + output (cache reads are re-reads of context, not new tokens)
		print(f"{r['input'] + r['cache_creation'] + r['output']} {r['model']}")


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
	if cmd == "daily":
		daily(int(a[a.index("--days") + 1]) if "--days" in a else 7,
		      int(a[a.index("--peak") + 1]) if "--peak" in a else DAILY_PEAK); return
	if cmd == "brief":
		brief(provider=prov); return
	if cmd == "agent-tokens" and len(a) > 1:
		agent_tokens(a[1]); return
	if cmd == "backfill":
		ss = all_sessions(provider=prov)
		if not ss:
			print(_checked()); return
		rows = collect_sessions(ss, False)
		upsert(rows)
		n_sess = sum(1 for r in rows if r["kind"] == "session")
		n_ag = len(rows) - n_sess - sum(1 for r in rows if r["kind"] == "review")
		print(f"backfilled {len(rows)} transcript(s) ({n_sess} session(s), {n_ag} agent(s)) across {len(ss)} session(s) -> {LEDGER}")
		return
	if cmd not in ("show", "record"):
		print(__doc__)
		raise KitError()
	ss = all_sessions(provider=prov)
	if len(a) > 1 and a[1] == "--all":
		picked = ss
	elif len(a) > 1:
		target = a[1]
		picked = [s for s in ss if s["sid"] == target or s["sid"].startswith(target)]
		if not picked and os.path.isfile(target):
			picked = [{"provider": prov, "sid": os.path.splitext(os.path.basename(target))[0], "main_path": target, "mtime": 0, "files": [(target, "session")]}]
	else:
		picked = ss if cmd == "record" else ss[:1]
	if not picked:
		print(_checked()); return
	rows = collect_sessions(picked, len(picked) == 1, changed_only=cmd == "record" and len(a) == 1)
	if cmd == "record":
		if rows:
			upsert(rows)
		count = len({(r["project_id"], r["provider"], r["session"]) for r in rows})
		print(f"recorded {len(rows)} transcript(s) of {count} session(s) -> {LEDGER}")


if __name__ == "__main__":
	main()
