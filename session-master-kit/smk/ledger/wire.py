"""Versioned ledger records. Field lists use ? for optional fields and ~ for nullable types."""

from functools import lru_cache
import json
import re

from smk.base import local_rows, versions
from smk.base.errors import KitError

FIELDS = {
	"New ledger line": "v:3 n:i by:s project:s ts:t op:s put:o kit?:s session?:s fence?:i req?:s batch?:s date?:d owners?:o",
	"T7": "schema:1 project_id:s title:s added:d source:s session:s ts:t order:pair stage:s after:a project?:s topic?:s category?:s importance?:s only_provider?:s pref_provider?:s pref_model?:s q?:[i] dependency?:o completion?:s kit?:s fence?:i req?:s batch?:s imported?:b raw?:s raw_closed?:b text_set?:b",
	"T7/body": "schema:1 text:s",
	"T7/progress": "schema:1 state:s updated_by:s updated_at:e revision:i progress_is_explicit:b accumulated_seconds:f ever_started:b note:s progress_pct?:i est_seconds?:i initial_est_seconds?:i remaining_seconds?:i started_at?:e completed_at?:e eta_epoch?:e origin?:s owner_run?:s snooze_until?:e",
	"T7/correction/10": "schema:1 project_id:s fence?:i rule:s owner_run:s~ previous:s state:s",
	"T7/assessment/10": "schema:1 project_id:s ts:t models:a complexity:s quality:i~ confidence:s confidence_note:s category:s title:s note:s completion?:s",
	"T7/stage/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date:d imported?:b stage:s text?:s reason?:s note?:s outcome?:s superseded_by?:i duplicate_of?:i checks?:s left?:s quiet_questions?:s model?:s provider?:s models?:a doc_consolidation?:o complexity?:s quality?:i confidence?:s confidence_note?:s",
	"T7/amend/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date:d imported?:b text:s",
	"T7/bookmark": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b bookmarked:b",
	"T7/link/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b q?:[i] demo?:s review?:s answers?:b",
	"T7/wait/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b action:s reason:s q?:i",
	"T7/dep_done/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b key:s",
	"T7/wait_release/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b",
	"T7/release/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b version:s completion:s push:s note:s",
	"T7/merge/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b agent:s paths:[s] files:i plus:i minus:i",
	"T7/size/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b files?:i plus?:i minus?:i assets?:i agent?:s run_id?:s",
	"T7/check/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b run?:i passed?:i failed?:i recheck?:s batch?:s jobs?:[s] scope?:s tests?:s outcome?:s",
	"T7/model_reason/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b agent:s provider:s model:s tier:s reason:s",
	"T7/spend/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b usd:f provider?:s requests?:i redos?:i note?:s",
	"T7/tokens/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b tokens?:i seconds?:i agent?:s agent_kind?:s model?:s model_id?:s run_id?:s note?:s correction?:b split?:i total?:i total_seconds?:i",
	"P:abcdef0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b",
	"R:a1": "schema:1 project_id:s agent:s tasks?:[i] provider?:s model?:s model_id?:s agent_kind?:s effort?:s time?:t result?:s rework?:i note?:s handover?:s verdict?:s",
	"R:a1/usage": "schema:1 tokens?:i seconds?:i charged?:b unallocated?:[s] owners?:[s] shares?:a order?:pair ts?:t session?:s kit?:s fence?:i date?:d note?:s",
	"V:3": "schema:1 tasks:[i] project_id?:s review:s change:s kind:s place:s claim:s grade:s by:s ts:t",
	"V:3/1": "schema:1 verdict:s reason:s by:s ts:t",
	"M5": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b job:s run_id:s text:s route:o",
	"M5/receipt": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b delivery:s reason:s",
	"Q8": "schema:1 project_id:s title:s project:s topic?:s starter:s turn:s revision:i last:i chat?:b by_answer?:b info?:b",
	"Q8/1": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b side:s turn:s revision:i text:s ask?:b no_answer?:b stays?:b tracked?:b board?:s where?:s task?:s blocks?:[i] proposed_answers?:a default?:s~ prompt?:s chosen?:s~ answer_id?:s answer_title?:s answer_tasks?:[i] pictures?:a replace_pictures?:b snap?:a approval?:i all_pictures?:b decision?:o by?:i split_from?:i history?:a edited_at?:t informed_at?:t batch?:s project?:s topic?:s title?:s agent?:s answer_type?:s answered_at?:s asked?:s asked_at?:s category?:s closure?:s prov_flags?:b raw?:s raw_closed?:b recorded_by?:s session_name?:s source?:s model?:s",
	"Q8/read": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b master_revision:i~",
	"Q8/bookmark": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b bookmarked:b",
	"Q8/2/handled": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b answer_id:s by:s note?:s task?:i",
	"Q8/notice/k": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b key:s revision:i text:s task?:i",
	"Q8/note/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b text:s",
	"Q8/similar/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b other:i reason:s",
	"Q8/asked/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date:d imported?:b asked_at?:s reason?:s",
	"Q8/continuous/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b continuous:b",
	"Q8/button_check_skipped/10.0": "schema:1 project_id:s ts:t order:pair session:s kit?:s fence?:i req?:s date?:d imported?:b reason:s",
	"Q8/picture/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b pictures:a replace_pictures?:b snap?:a",
	"Q8/edit/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b pictures:a replace_pictures?:b snap?:a",
	"Q8/script/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b actions:a",
	"Q8/script_result/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b script_run:s action:s started:t status:s exit:i~ note:s text:s",
	"Q8/close/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b closure:s text?:s days?:i",
	"Q8/merge/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b into:i",
	"Q8/unmerge/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b merge:s",
	"Q8/split/10.0": "schema:1 project_id:s ts:t order:pair session?:s kit?:s fence?:i req?:s date?:d imported?:b new:i",
	"F:session": "schema:1 day:s row:o",
	"F:compaction": "schema:1 row:o",
	"F:restart": "schema:1 row:o",
	"F:setting": "schema:1 row:o",
	"F:refusals": "schema:1 day:d projects:o",
	"F:savings": "schema:1 day:d guards:o",
	"F:session.row": "file:s provider:s kind:s model:s effort?:s session:s project_id?:s job?:s job_kind?:s start:s started?:s duration_s:i active_s:i~ active_basis:s requests:i input:i cache_read:i cache_creation:i output:i total_in:i peak_context:i last_context:i base_context:i brief_chars:i fresh:i cold_cache_spikes:i cold_cache_tokens:i grown?:i",
	"F:compaction.row": local_rows.FIELDS["compactions.jsonl"].removeprefix("schema:1 "),
	"F:restart.row": "epoch_seconds:e what:s pid:i fence?:i kit?:s name?:s port?:i",
	"F:setting.row": "epoch_seconds:e file:s who:s value:o",
	"F:savings guard": "events:i tokens_saved:i usd_saved:f potential_tokens:i potential_usd:f over_cap:i",
	"archive/T7": "schema:1 project_id:s ts:t",
	"archive/Q7": "schema:1 project_id:s ts:t",
	"next/T": "schema:1 next:i",
	"next/Q": "schema:1 next:i",
	"next/M": "schema:1 next:i",
	"gap": "schema:1 n:i",
	"Move line": "moved:o n:i v:3",
	".snapshot": "v:3 n:i history:[s] values:o past:[s] versions:o next_ids:o",
	".past": "v:3 snapshot:s values:o",
}


def _pattern(example):
	"""Use the example keys as templates for numbered entries."""
	pattern = example.replace("10.0", r"[1-9][0-9]*\.[0-9]+").replace("/10", r"/[1-9][0-9]*")
	return (pattern.replace("T7", "T[1-9][0-9]*").replace("M5", "M[1-9][0-9]*")
	        .replace("Q8", "Q[1-9][0-9]*").replace("/2/handled", "/[1-9][0-9]*/handled")
	        .replace("/1", "/[1-9][0-9]*").replace("/notice/k", "/notice/[^/]+")
	        .replace("P:abcdef0", "P:[a-f0-9]{7,64}").replace("R:a1", "R:[a-zA-Z0-9_.-]{1,128}")
	        .replace("V:3", "V:[1-9][0-9]*").replace("archive/Q7", "archive/Q[1-9][0-9]*"))


@lru_cache(maxsize=1)
def _keys():
	"""Compile ledger patterns on first dispatch, outside hook startup."""
	return [(re.compile(_pattern(k)), k) for k, spec in FIELDS.items() if spec.startswith("schema:")]


_PROGRESS = "progress_pct est_seconds initial_est_seconds remaining_seconds started_at completed_at eta_epoch origin owner_run snooze_until".split()
_CLOCK = {"F:compaction", "F:restart", "F:setting"}


def checked(row):
	"""Validate the whole command before touching counters, indexes or files."""
	try:
		versions.check_version(row, "v", (2, 3))
	except KitError as exc:
		raise KitError(f"ledger.jsonl revision {row['n']}: {exc}") from exc
	if row["v"] == 2:
		if any(isinstance(v, dict) and "schema" in v for v in row["put"].values()):
			raise KitError("Unexpected value schema on a v2 ledger revision")
		return
	versions.check(row, FIELDS["New ledger line"])
	if "req" in row and not re.fullmatch("[0-9a-f]{32}", row["req"]):
		raise KitError("Invalid ledger request ID")
	for key, value in row["put"].items():
		validate(key, value, row["n"])
		if key.startswith("next/") and value["next"] < 1:
			raise KitError("Invalid ID watermark")
		if key.endswith("/body") and key[:-5] not in row["put"]:
			raise KitError("Task body without its task")
		if key == "gap" and value["n"] != row["n"] and not (
		        row["op"] == "restore" and 0 < value["n"] < row["n"]):
			raise KitError("Invalid gap number")


def hydrate(self, values):
	"""Load all resident raw values. Deferred turns stay lazy."""
	for key, value in values.items():
		if isinstance(value, dict) and "schema" in value:
			validate(key, value, self.versions[key])
			if re.fullmatch(r"T\d+", key) and self.versions.get(key + "/body", self.n + 1) > self.versions[key]:
				raise KitError("Missing or later task body for " + key)
			self.stored[key] = value
	for key, value in self.stored.items():
		if key.startswith("R:") and key.endswith("/usage"):
			_allocation(key, value, values.get(key[:-6]))
		values[key] = project(key, value, self.stored)


def prior(con, light, row):
	"""Supply the prior body and summary when validating a partial state."""
	if row.get("v") == 3:
		for key, record in row["put"].items():
			if key.startswith("Q") and isinstance(record, dict) and record.get("tracked") and isinstance(record.get("prompt"), str):
				target = record["prompt"].partition("@")[0]
				for version, data in con.execute("SELECT version, value FROM vals WHERE key=?", (target,)):
					light.versions[target] = version
					prompt = light.values[target] = versions.loads(data)
					if "schema" not in prompt and (prompt.get("turn") == "reopen" or prompt.get("turn") == "reply" and prompt.get("ask")):
						prefix = target.partition("/")[0] + "/"
						for name, rev, raw in con.execute("SELECT key, version, value FROM vals WHERE key GLOB ?", (prefix + "*",)):
							if name[len(prefix):].isdigit() or name.startswith((prefix + "picture/", prefix + "edit/")):
								light.versions[name] = rev
								light.values[name] = versions.loads(raw)
			if key.startswith("R:"):
				other = key[:-6] if key.endswith("/usage") else key + "/usage"
				if other not in row["put"]:
					for data, in con.execute("SELECT value FROM vals WHERE key=?", (other,)):
						value = light.values[other] = versions.loads(data)
						if "schema" in value:
							light.stored[other] = value
			if key.startswith("T") and key[1:].isdigit() and key + "/body" not in row["put"]:
				for name, data in con.execute("SELECT key, value FROM vals WHERE key IN (?,?)", (key, key + "/body")):
					value = versions.loads(data)
					if isinstance(value, dict) and "schema" in value:
						light.stored[name] = value


def _value(value):
	"""Stored JSON of one value."""
	return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _line(raw):
	"""A revision line without its line end."""
	return raw.rstrip(b"\r\n")


def _allocation(key, usage, run):
	"""Verify the complete allocation before a reader can index it by task."""
	if run is None:
		raise KitError("Missing run for " + key)
	tasks = run.get("tasks", [])
	if any(field in usage and len(usage[field]) != len(tasks) for field in ("owners", "shares")):
		raise KitError("Allocation length does not match tasks for " + key)
	shares = usage.get("shares", [])
	for task, share in zip(tasks, shares):
		versions.check(share, "id:i tokens?:i seconds?:i")
		if share["id"] != task or not share.keys() & {"tokens", "seconds"}:
			raise KitError("Invalid task share for " + key)
	for field in ("tokens", "seconds"):
		if any(field in share for share in shares):
			if not all(field in share for share in shares) or sum(s[field] for s in shares) != usage.get(field):
				raise KitError("Shares do not match " + field + " for " + key)


def projection(put, state):
	"""A body must have a matching task and precede its first use."""
	from collections import ChainMap
	stored = state.stored
	for key, value in put.items():
		if key.startswith("R:"):
			if key.endswith("/usage"):
				_allocation(key, value, put.get(key[:-6], state.values.get(key[:-6])))
			elif key + "/usage" not in put and key + "/usage" in stored:
				_allocation(key + "/usage", stored[key + "/usage"], value)
		if key.startswith("Q") and value.get("tracked"):
			from smk.ledger import question_wire
			question_wire.check_answer(state, key, value)
		if re.fullmatch(r"T\d+", key) and key + "/body" not in put and (key not in stored or key + "/body" not in stored):
			raise KitError("Missing task body for " + key)
	sources = ChainMap(put, stored)
	return {key: project(key, value, sources) for key, value in put.items()}


def kind(key):
	"""Select independently of the command that wrote the entry."""
	for pattern, name in _keys():
		if pattern.fullmatch(key):
			return name
	raise KitError("Unsupported ledger key")


def condition(text):
	"""Convert the checked command syntax exactly once."""
	if re.fullmatch("[TQ][1-9][0-9]*", text):
		return {"task" if text.startswith("T") else "question": int(text[1:])}
	name, _, arg = text.partition(" ")
	if name == "author":
		key, _, detail = arg.partition(" ")
		return dict(author=key, **({"text": detail} if detail else {}))
	return {name: arg}


def reference(item):
	"""Validate and render a typed dependency for existing task consumers."""
	for name in ("task", "question", "agent", "version", "date", "author"):
		if isinstance(item, dict) and name in item:
			value = item[name]
			if name in ("task", "question"):
				versions.check(item, name + ":i")
				if value > 0:
					return ("T" if name == "task" else "Q") + str(value)
			else:
				versions.check(item, "author:s text?:s" if name == "author" else name + ":s")
				if value:
					return name + " " + value + (" " + item["text"] if "text" in item else "")
	raise KitError("Invalid task dependency")


def validate(key, value, n):
	"""Check one value before accepting any part of its command."""
	try:
		versions.check_version(value)
		name = kind(key)
		versions.check(value, FIELDS[name])
		if name == "Q8/similar/10.0" and (value["other"] < 1 or key.startswith(f"Q{value['other']}/")):
			raise KitError("Invalid similar question number")
		if "order" in value and value["order"][0] > n:
			raise KitError("Future creation revision")
		if name == "T7":
			if "dependency" in value:
				versions.check(value["dependency"], "project_id:s session:s date:d ts:t order:pair reason?:s")
			authors = set()
			for item in value["after"]:
				if reference(item) == key or item.get("author") in authors:
					raise KitError("Self dependency or repeated confirmation")
				if "author" in item:
					authors.add(item["author"])
		if name == "T7/progress" and not 0 <= value.get("progress_pct", 0) <= 100:
			raise KitError("Invalid progress percentage")
		if name == "T7/assessment/10" and value["quality"] is not None and not 1 <= value["quality"] <= 5:
			raise KitError("Invalid assessment quality")
		if name == "T7/link/10.0" and not any(value.get(k) for k in ("demo", "review", "q")):
			raise KitError("Missing link target")
		if name == "T7/wait/10.0" and (value["action"] not in ("start", "end") or value["reason"] == "question" and not value.get("q")):
			raise KitError("Invalid wait")
		if name == "T7/stage/10.0" and value["stage"] in ("done", "status") and "text" not in value:
			raise KitError("Missing stage text")
		if name == "T7/size/10.0" and not value.keys() & {"files", "plus", "minus"}:
			raise KitError("Missing size measurement")
		if name == "T7/check/10.0":
			counts, attempt = {"run", "passed", "failed"}, {"batch", "jobs"}
			if not (counts <= value.keys() and not value.keys() & (attempt | {"tests", "scope", "outcome"})
			        or attempt <= value.keys() and not value.keys() & (counts | {"recheck"})):
				raise KitError("Invalid check variant")
		if name in ("T7/tokens/10.0", "R:a1/usage") and not value.keys() & {"tokens", "seconds"}:
			raise KitError("Missing measurement")
		if name.startswith("F:") and "row" in value:
			row = value["row"]
			versions.check(local_rows.compaction(row, writing=True) if name == "F:compaction" else row, FIELDS[name + ".row"])
		if name == "F:savings":
			for guard in value["guards"].values():
				versions.check(guard, "events:i tokens_saved:i usd_saved:f potential_tokens:i potential_usd:f over_cap:i")
		if name == "F:refusals" and not all(type(rows) is dict and all(type(i) is int for i in rows.values()) for rows in value["projects"].values()):
			raise KitError("Invalid refusal counters")
		if name.startswith("Q8"):
			from smk.ledger import question_wire
			question_wire.validate(name, value)
	except KitError as exc:
		label = key if re.fullmatch("[A-Za-z0-9_./:-]{1,128}", key) else "(unknown)"
		raise KitError(f"ledger.jsonl revision {n}, {label}: {exc}") from exc


def _local_time(row, field, previous):
	"""Attach the offset at the recorded local instant only to a carried-over wall clock."""
	value = row.get(field)
	if not isinstance(value, str) or value != previous.get(field):
		return
	value = value.removesuffix(" (backfill)")
	if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?)?", value):
		return
	from datetime import datetime
	try:
		# Older run reports compare the wall clock with a space-separated local cutoff.
		row[field] = datetime.fromisoformat(value).astimezone().isoformat(sep=" " if field == "time" else "T")
	except (ValueError, OverflowError, OSError):
		pass	# Leave invalid data for the usual field check.


def encode_put(values, put, previous=None):
	"""Prepare complete replacements after plugins have staged all companion changes."""
	out = {}
	for key, original in put.items():
		name = kind(key)
		if isinstance(original, dict) and "schema" in original:
			versions.check_version(original)
			out[key] = original
			continue
		if name.startswith("next/") or name == "gap":
			out[key] = {"schema": 1, "n" if name == "gap" else "next": original}
			continue
		if not isinstance(original, dict):
			raise KitError("Invalid ledger value for " + name)
		v = out[key] = dict(schema=1, **original)
		old = previous.get(key) if previous is not None and key not in values else None
		if name in ("R:a1", "T7", "Q8/1") and isinstance(old, dict) and "schema" not in old:
			_local_time(v, "time" if name == "R:a1" else "ts", old)
			if name == "T7" and isinstance(v.get("dependency"), dict) and v["dependency"] == old.get("dependency"):
				v["dependency"] = dict(v["dependency"])
				_local_time(v["dependency"], "ts", old["dependency"])
		if name == "T7":
			if v.get("project") is None:
				v.pop("project", None)
			if not isinstance(v.get("after"), list) or not all(isinstance(x, str) for x in v["after"]):
				raise KitError("Missing or invalid task dependencies")
			v["after"] = [condition(x) for x in v["after"]]
			body = key + "/body"
			text = v.pop("text", "")
			if key not in values or body not in values or values[body]["text"] != text:
				out[body] = dict(schema=1, text=text)
		elif name == "T7/correction/10" and v.get("fence") is None:
			v.pop("fence", None)
		elif name == "T7/assessment/10":
			if str(v.pop("task_id", key.split("/")[0])).lstrip("Tt") != key[1:].split("/")[0]:
				raise KitError("Assessment task mismatch")
		elif name == "T7/progress":
			for field in _PROGRESS:
				if v.get(field) is None:
					v.pop(field, None)
			if v.get("progress_is_explicit") in (0, 1):
				v["progress_is_explicit"] = bool(v["progress_is_explicit"])
		elif name in ("R:a1", "P:abcdef0", "V:3"):
			field = {"R:a1": "run_id", "P:abcdef0": "hash", "V:3": "id"}[name]
			if field in v and str(v.pop(field)) != key[2:]:
				raise KitError("Key and stored identity disagree")
		elif name in _CLOCK:
			v["row"] = dict(local_rows.compaction(v["row"], writing=True) if name == "F:compaction" else v["row"])
			v["row"]["epoch_seconds"] = v["row"].pop("ts")
		elif name.startswith("Q8"):
			from smk.ledger import question_wire
			question_wire.prepare(name, v)
	return out


def project(key, raw, bodies):
	"""Restore the in-memory view without changing the value used by SQLite or sealing."""
	if key == "F:compaction" and isinstance(raw, dict) and isinstance(raw.get("row"), dict):
		raw = dict(raw, row=local_rows.compaction(raw["row"]))
	if not isinstance(raw, dict) or "schema" not in raw:
		return raw
	v = dict(raw)
	del v["schema"]
	if key.startswith("next/"):
		return v["next"]
	if key == "gap":
		return v["n"]
	if re.fullmatch(r"T\d+", key):
		v["text"] = bodies[key + "/body"]["text"]
		v["after"] = [reference(x) for x in v["after"]]
	elif "/assessment/" in key:
		v["task_id"] = key[1:].split("/")[0]
	elif key.endswith("/progress"):
		v = dict(dict.fromkeys(_PROGRESS), **v)
		v["progress_is_explicit"] = int(v["progress_is_explicit"])
	elif "/" not in key and key.startswith(("R:", "P:", "V:")):
		v[{"R": "run_id", "P": "hash", "V": "id"}[key[0]]] = int(key[2:]) if key.startswith("V:") else key[2:]
	elif key in _CLOCK:
		v["row"] = dict(v["row"])
		v["row"]["ts"] = v["row"].pop("epoch_seconds")
	elif key.startswith("Q"):
		from smk.ledger import question_wire
		question_wire.project(v)
	return v
