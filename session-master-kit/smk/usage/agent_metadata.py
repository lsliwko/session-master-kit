"""Resolve agent metadata from recorded run evidence and provider model tiers."""
from collections import defaultdict
from functools import cached_property
import os
import re
import time

from smk.base.binding import for_master
from smk.ledger import access

M = globals().get("M")
NOT_RECORDED = "not recorded"
_MISSING = {"", "?", "unknown", NOT_RECORDED}
_TIERS = {"top", "mid", "light", "deep"}
_DEFAULT_MODELS = {"auto", "default", "inherit"}
_FIELD = re.compile(r"(?im)^\s*(?:[-*]\s+|\d+\.\s+)?(?:agent |job )?(provider|model|kind):[ \t]*`?([\w./:+-]+)")
_RULES_KIND = re.compile(r"\brules --kind ([\w-]+)")
_TASK = re.compile(r"(?<!\w)t(\d+)\b", re.I)


def known(*values):
	"""First recorded field, treating legacy placeholders as missing."""
	return next((v.strip() for v in values if isinstance(v, str) and v.strip().lower() not in _MISSING), "")


def text_fields(text):
	"""Metadata explicitly named in a brief or status file."""
	fields = {}
	for key, value in _FIELD.findall(text):
		fields.setdefault(key.lower(), value)
	if "kind" not in fields:
		match = _RULES_KIND.search(text)
		if match:
			fields["kind"] = match[1]
	return fields


_HEADERS = {}	# path -> (inode, size, mtime_ns, ctime_ns) and the fields read from the file then
_SETTLE = 2.0	# a file written just now could change again within the timestamp granularity: not kept


def _header(path):
	"""Read the metadata fields from the beginning of a brief or status file; an unchanged file is not read again."""
	try:
		st = os.stat(path)
		stamp = st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
		hit = _HEADERS.get(path)
		if hit is not None and hit[0] == stamp:
			return dict(hit[1])
		with open(path, encoding="utf-8-sig", errors="replace") as f:
			fields = text_fields(f.read(16384))
	except OSError:
		return {}
	if time.time() - st.st_mtime > _SETTLE:
		_HEADERS[path] = stamp, fields
	return dict(fields)


def _key(value):
	"""Normalize a transcript filename or agent ID for lookup."""
	path = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
	return re.sub(r"\.jsonl?$", "", path).lower()


class Sources:
	"""Index recorded metadata once per resolution pass."""

	def __init__(self, stats_rows=None):
		"""Use the supplied transcript summaries or load them on demand."""
		self.stats_rows = stats_rows

	@cached_property
	def tiers(self):
		"""Return configured model tiers with saved dashboard overrides applied."""
		return M.P.model_tiers(M.CONFIG, M.P.saved_settings(M.STATE, M.CONFIG))

	@cached_property
	def task_metadata(self):
		"""Collect task categories and titles and group recorded job kinds by agent."""
		from smk.ledger import task_trace
		events = for_master(task_trace, M._submod)._all_events()
		facts = access.current(M._submod).task_facts(events)
		titles, agent_kinds = {}, defaultdict(set)
		for event in events:
			if event["kind"] != "t":
				continue
			if event.get("title"):
				titles[event["id"]] = event["title"]
			if event["event"] == "tokens" and event.get("agent") and known(event.get("agent_kind")):
				agent_kinds[event["agent"]].add(event["agent_kind"])
		return facts, titles, agent_kinds

	def _kind(self, name, tasks):
		"""Infer the job kind from linked task records."""
		if not tasks:
			return ""
		facts, titles, agent_kinds = self.task_metadata
		kinds = agent_kinds.get(name, ())
		if len(kinds) == 1:
			return next(iter(kinds))
		return (next((facts[n]["category"] for n in tasks if facts.get(n, {}).get("category")), "")
		        or M.infer_category([name], " ".join(titles.get(n, "") for n in tasks)) or "")

	@cached_property
	def registry(self):
		"""Index current and archived registry entries by job name and agent ID."""
		index = defaultdict(list)
		from smk.ledger import task_trace
		for entry in for_master(task_trace, M._submod)._all_procs():
			for key in {entry.get("agent"), entry.get("agent_id")} - {None, ""}:
				index[key].append(entry)
		return index

	def entry(self, row):
		"""Find the matching registration without borrowing metadata from a later run of the job."""
		entries = self.registry.get(row.get("agent"), ()) or self.registry.get(row.get("agent_id"), ())
		run_id = row.get("run_id")
		if run_id:
			return next((entry for entry in reversed(entries) if entry.get("run_id") == run_id), {})
		agent_id = row.get("agent_id")
		exact = next((entry for entry in reversed(entries) if agent_id and entry.get("agent_id") == agent_id), None)
		return exact or next((entry for entry in reversed(entries) if not row.get("time") or not entry.get("added")
		                      or entry["added"] <= row["time"]), {})

	@cached_property
	def transcripts(self):
		"""Index transcript summaries by identity and by task and token count."""
		by_key, by_task_usage = defaultdict(list), defaultdict(list)
		rows = self.stats_rows if self.stats_rows is not None else M._jsonl(os.path.join(M.STATE, "session-stats.jsonl"))
		synthetic = M.P.synthetic_models()
		for row in rows:
			label = str(row.get("kind") or "")
			model = known(row.get("model"))
			if not label.startswith("agent") or not model or model in synthetic:
				continue
			path = row.get("file") or row.get("transcript_path") or row.get("transcript") or ""
			title = label.partition(":")[2].strip().split()
			for key in {_key(path), _key(M.P.transcript_agent_id(path)), _key(row.get("agent_id")),
			            _key(row.get("session")), _key(row.get("session_id")), _key(title[0] if title else "")} - {""}:
				by_key[key].append(row)
			tokens = row.get("fresh") or sum(row.get(field) or 0 for field in ("input", "cache_creation", "output"))
			if tokens:
				for task in set(_TASK.findall(label)):
					by_task_usage[(int(task), tokens)].append(row)
		return by_key, by_task_usage

	def transcript(self, row, entry, tasks):
		"""Use matching sub-agent summaries, with task and token count as a legacy fallback."""
		by_key, by_task_usage = self.transcripts
		for value in (row.get("transcript_path"), row.get("transcript"), row.get("agent_id"),
		              entry.get("agent_id"), row.get("session"), row.get("agent")):
			key = _key(value)
			if not key or re.fullmatch(r"(?:agent-)?t\d+", key):
				continue
			matches = by_key.get(key, ())
			if len({(r.get("provider"), r.get("model")) for r in matches}) == 1:
				return matches[0]
		matches = {id(r): r for task in tasks for r in by_task_usage.get((task, row.get("tokens")), ())}
		if len(matches) == 1:
			return next(iter(matches.values()))
		return {}

	def _notes(self, name, entry):
		"""Recover fields from the status file, then fill gaps from available briefs."""
		if not name or name in (".", "..") or "/" in name or "\\" in name:
			return {}
		default_status = M.default_status(name)
		status = M.status_abspath(entry if entry.get("status") else dict(entry, status=default_status))
		fields = _header(status)
		if len(fields) == 3 and fields["model"].lower() not in _TIERS | _DEFAULT_MODELS:
			return fields
		briefs = [M.find_brief(name, M.entry_key(entry) if entry else None) or "",
		          os.path.join(M.job_tools(name), "brief.md")]
		if entry.get("work_dir"):
			briefs[:0] = [os.path.join(entry["work_dir"], file) for file in ("brief.md", "prompt.md")]
		for brief in briefs:
			for key, value in _header(brief).items():
				if not known(fields.get(key)) or (key == "model" and fields[key].lower() in _TIERS | _DEFAULT_MODELS):
					fields[key] = value
			if len(fields) == 3 and fields["model"].lower() not in _TIERS | _DEFAULT_MODELS:
				break
		return fields

	def resolve(self, row, entry=None, *, prompt="", use_transcript=True):
		"""Return provider, model and kind, using blanks for fields with no evidence."""
		historical = entry is None
		if entry is None:
			entry = self.entry(row)
		name = str(entry.get("agent") or row.get("agent") or "")
		tasks = access.current(M._submod).task_ids(row.get("tasks") or entry.get("tasks"))
		if not tasks:
			prefix = re.match(r"(?:t\d+-)+", name, re.I)
			tasks = [int(n) for n in _TASK.findall(prefix[0])] if prefix else []
		kind = known(row.get("kind"), entry.get("job_kind"))
		provider = known(row.get("provider"), entry.get("provider"))
		reported = known(row.get("model"))
		model_id = known(row.get("model_id"))
		exact = next((value for value in (model_id, reported) if re.search(r"\d", value)), "")
		recorded = known(exact, entry.get("observed_model"))
		model = known(model_id, reported, entry.get("model_id"), entry.get("requested_model"), entry.get("brief_model"))
		transcript = self.transcript(row, entry, tasks) if use_transcript and not (recorded and provider) else {}
		if not (kind and (provider or transcript.get("provider"))
		        and (recorded or transcript.get("model") or (model and model.lower() not in _TIERS | _DEFAULT_MODELS))):
			notes = {} if historical and not entry and name in self.registry else self._notes(name, entry)
			notes.update(text_fields(prompt))
		else:
			notes = {}
		kind = known(kind, notes.get("kind")) or self._kind(name, tasks)
		named = known(notes.get("model"))
		if model.lower() in _TIERS | _DEFAULT_MODELS and named and named.lower() not in _TIERS | _DEFAULT_MODELS:
			model = named
		model = known(recorded, transcript.get("model"), model, named)
		provider = M.P.canonical_provider(known(provider, transcript.get("provider"), notes.get("provider")))
		if not provider:
			owners = [p for p, tiers in self.tiers.items() if model in tiers.values() and model.lower() != "auto"]
			provider = M.P.infer_provider_from_model(model) or (owners[0] if len(owners) == 1 else "")
		if model.lower() in _TIERS:
			model = self.tiers.get(provider, {}).get(model.lower(), "")
		if model.lower() in _DEFAULT_MODELS:
			model = ""
		return provider, model, kind

