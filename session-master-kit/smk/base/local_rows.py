"""Versioned local records. Field lists use ? for optional fields and ~ for nullable types."""

FIELDS = {
	"keywords.jsonl": "schema:1 project:s words:[s] source:s date:d",
	"decision export": "schema:1 enabled:b moved?:b path:s stem:s token:s warning?:s old?:s",
	"question-scripts/runs.json": "schema:1 q:i action:s label:s project:s spec:o status:s started:e runner?:o child?:o ended?:e exit?:i~ tail?:[s] note?:s posted?:b chatted?:b chat_tries?:i chat_after?:e",
	"agent-runs.jsonl": "schema:1 cache_read_tokens?:i~ cache_write_tokens?:i~ changes?:i commands?:i continued?:i effort:s~ ended:s exit:i failed?:i five_hour_after?:f five_hour_before?:f follow_up:b greps?:i index_searches?:i input_tokens?:i~ job:s kind:s line_reads?:i model:s~ output_tokens?:i~ owner:s project_id:s provider:s run_id:s seconds:f~ session:s~ status:s tasks:a tokens:i~ tokens_cached?:i tokens_in?:i tokens_out?:i tokens_thinking?:i weekly_after?:f weekly_before?:f",
	"procs.json agent": "schema:1 added:s agent:s agent_id?:s~ agent_run?:o announced?:s archived?:s brief_effort?:s brief_model?:s brief_path?:s by?:s context_limit?:o~ continues?:a detached?:b done?:b done_by?:s ended?:s external?:b final?:s finished?:s finished_tokens?:b first_request?:o followup_from?:s~ followups?:b handoff_seen?:f held?:s held_status?:s~ job_kind?:s kind:s launch_effort?:s launcher_lstart?:s launcher_pid?:i~ length?:s log?:s lstart:s mail_run?:s~ model_id?:s model_reason?:s~ observed_effort?:s observed_model?:s~ orphaned?:b outcome?:s owner:s pending_history?:o~ pid:i~ project_id:s provider?:s released?:s reported?:s requested_model?:s result?:s run_id:s status:s~ status_base?:s status_root?:s tasks?:a tasks_from?:s temp?:s~ what:s work_dir?:s worker_exit?:f~ worker_lstart?:s~ worker_pid?:i~ worker_rc?:i~ worker_seconds?:f~ worker_tokens?:i~ reporting?:e manual_devices?:[s] wake?:s",
	"procs.json other": "schema:1 added:s adopted_from?:a cmd:s detached:b ended?:s log:s~ lstart:s owner:s pid:i project_id:s status:s~ what:s",
	"master-inbox.jsonl": "schema:1 ts:t from:s text:s project_id:s pid:i~ to?:s run_id?:s fence?:i answer_id?:s handled?:b handled_refs?:a answer_reminder_at?:e record?:s inbox_id?:i",
	"mailbox message": "schema:1 ts:t by:s agent:s run_id:s text:s",
	"mailbox receipt": "schema:1 ts:t how:s",
	"author-shown.json": "schema:1 baseline:o sessions:o partly?:o",
	"session-stats.jsonl": "schema:1 active_basis?:s active_s?:i~ activities?:o activity_hours?:o base_context?:i biggest?:a brief_chars?:i cache_creation:i cache_creation_1h?:i cache_pauses?:a cache_read:i cold_cache_spikes?:i cold_cache_tokens?:i cost_weight_basis?:s duration_s?:i effort?:s file:s fresh:i grown?:i input:i job?:s job_kind?:s kind:s last_context?:i model?:s mtime_ns?:i output:i peak_context?:i price_extra?:o project_id?:s provider:s requests:i reread?:o restarts?:a rows_archived?:i session?:s size?:i start:s start_requests?:a started?:s targets?:a tools?:o total_in:i price_other?:o price_unlisted?:o",
	"compactions.jsonl": "schema:1 epoch_seconds:e session_id:s event:s id?:s end_epoch_seconds?:e approximate?:b context?:i duration_ms?:i~ kind?:s master?:b post_tokens?:i~ pre_tokens?:i~ provider?:s timestamp?:s trigger?:s via?:s",
	"restarts.jsonl": "schema:1 epoch_seconds:e what:s pid:i fence?:i kit?:s name?:s port?:i",
	"setting-changes.jsonl": "schema:1 epoch_seconds:e file:s who:s value:o",
	"guard-savings.jsonl": "schema:1 event_id?:s guard:s over_cap?:i potential_tokens?:i potential_usd?:f~ tokens_saved:i epoch_seconds:e usd_saved:f",
	"savings-daily.jsonl": "schema:1 day:d guards:o",
	"command-refusals.json": "schema:1 agent:s agent_id:s gate:s project_id:s time:s tool:s",
	"queue.json": "schema:1 id:s~ next:i jobs:a paused:b paused_machines:[s] agents_since?:i agents_since_by?:o outbox?:a kept?:o",
	"Each job": "schema:1 id:i title:s task:i~ agent:s~ kind:s~ needs:[s] only:[s] not:[s] cpus:i mem_gb:f minutes:f~ priority:i after:[i] tree:s~ cwd:s outs:[s] out_to:s retries:i argv:[s] project:s state_dir:s state:s machine:s~ run:s~ attempt:i tries:i lost:i exit_code:i~ why:s~ added_ts:e waiting_since:e started_ts:e~ ended_ts:e~ cancel:b offset:i waiter:o~ marks:o",
	"Job options and results": "origin_v?:i origin_home?:s alone?:b blobs?:a blocked?:o class?:s copied?:s copy_s?:f declared?:a disk?:s end_code?:i end_works?:a key?:s moved?:s~ only_why?:s others?:a prefer?:[s] repeatable?:b start?:o started?:a started_mono?:f tree_digest?:s taken_from?:s unsure?:b use?:o why_main?:s works?:s rank?:i merged?:i hold?:b full?:o evictions?:i quiet_only?:b away?:b abandoned?:b",
	"start for agent or next": "job:s~ brief:s~ sha:s~ providers:[s] options:o follow_up:b fence:i~ base:s~ base_id:s~ expect:[s] when:a passed:a held:o~ begun:o~ told:a later:o~ run_seen:s~ root:s tasks?:[i] reason_asked?:b review?:b text?:s again?:b",
	"outbox item": "schema:1 key:s text:s state_dir:s reported?:b",
	"ended.jsonl": "schema:1 id:i run:s~ title:s state:s attempt:i added_ts:e started_ts:e~ ended_ts:e after:[i] blocked?:o tree_digest?:s start?:b command?:s",
	"Kit configuration": "schema:1 copies:o batch:o script_buttons:o hard_rules_areas:s git:s push_limit_per_day:i git_write_repos:a _comment:s state_dir:s work_zone:o work_sweep:o takeover_skills:a reread_guard:o agent_sandbox:o agent_block_light:o agent_kind_tiers:o general_settings:o provider_quotas:o model_tiers:o helper_llm:o context_cap:o main_context:o context_tuning:o precompact_guard:o plugins:o reviews:o agent_kind_efforts:o task_loop:o protected_files:a brief_hook_exempt_types:a messages:o questions_head:s tooling:o plugin_command_log:s projects:o project_name:s write_folders:a log_search:o doc_search:o code_search:o machine:o private:b",
	"General settings": "schema:1 follow_master_only:b enabled_providers:a provider_rules:o updated_at:s model_tiers:o quota_thresholds:o ollama_embed_model:s task_loop_nudges:o semantic_docs:b semantic_questions:b self_compaction:b",
	"Dashboard view": "schema:1 layout:o theme:s",
	"runners.json": "schema:1 metrics?:o~ queue:o runners:a",
}

FIELDS["session archive"] = FIELDS["session-stats.jsonl"]
FIELDS["agent_run"] = "follow_up:b index:s length?:s may_write?:a provider:s root:s sandbox:s~ start?:o~ startup:s work:s"

import os
import sys

from smk.base import versions
from smk.base.errors import KitError


CLOCKS = {"compactions.jsonl", "restarts.jsonl", "setting-changes.jsonl", "guard-savings.jsonl"}
DOCUMENTS = {"general-settings.json", "dashboard-view-settings.json", "runners.json", "author-shown.json"}


_WARNED = set()


def known(row, name, spec=None):
	"""Keep unlisted local data. Only the known fields go through field validation."""
	spec = spec or FIELDS.get(name)
	if not spec or not isinstance(row, dict):
		return row
	keys = versions._fields(spec)[0]
	extra = row.keys() - keys.keys()
	if not extra:
		return row
	if name not in _WARNED:
		_WARNED.add(name)
		print(f"{name}: unlisted local fields preserved", file=sys.stderr)
	return {k: v for k, v in row.items() if k in keys}


def check(row, name):
	"""Missing schema means legacy. Never turn an unfamiliar version into a new row."""
	if isinstance(row, dict) and "schema" in row:
		try:
			versions.check_version(row)
			if name not in CLOCKS or "ts" not in row:
				kind = "question-scripts/runs.json" if name == "runs.json" else name
				if name == "procs.json":
					kind += " agent" if row.get("kind") == "agent" else " other"
				known(row, kind)
		except KitError as exc:
			raise KitError(f"{name}: {exc}") from exc
	return row


def compaction(row, *, writing=False):
	"""Keep old readers on end and expose the unit explicitly in each new record."""
	row = dict(row)
	if row.get("trigger") is None:
		row.pop("trigger", None)
	source, dest = ("end", "end_epoch_seconds") if writing else ("end_epoch_seconds", "end")
	if source in row:
		if dest in row:
			raise KitError("Conflicting compaction end times")
		row[dest] = row.pop(source)
	return row


def read(name, row):
	"""Present old time and keyword names to readers, preserving the wire version."""
	check(row, name)
	if name == "compactions.jsonl" and isinstance(row, dict):
		row = compaction(row)
	if isinstance(row, dict) and "schema" in row:
		if name in CLOCKS:
			row = dict(row)
			if "epoch_seconds" not in row or "ts" in row:
				raise KitError(f"{name}: invalid epoch_seconds")
			row["ts"] = row.pop("epoch_seconds")
		elif name == "keywords.jsonl":
			if not row.get("words") or "key" in row:
				raise KitError("Invalid keyword group")
			row = dict(row, key=row["words"][0])
	return row


def new(name, row):
	"""Encode one independent row. Do not tag nested objects."""
	check(row, name)
	if name == "master-inbox.jsonl" and "schema" not in row:
		# Installed plugins can still send local wall time and omit the default project.
		from smk.base import timefmt
		row = {"project_id": "home", **row}
		local = timefmt.parse_local(row.get("ts"), "%Y-%m-%d %H:%M:%S")
		if local is not None:
			row["ts"] = timefmt.format_local(local, offset=True)
	row = {"schema": 1, **row}
	if name == "compactions.jsonl":
		row = compaction(row, writing=True)
	if name in CLOCKS and "ts" in row:
		row["epoch_seconds"] = row.pop("ts")
	if name == "keywords.jsonl" and row.pop("key", None) != row["words"][0]:
		raise KitError("First keyword and key disagree")
	if name == "master-inbox.jsonl":
		versions.check(known(row, name), FIELDS[name])
	check(row, name)
	return row


def settings(name, row):
	"""Check before using defaults. The schema is internal to the document."""
	check(row, name)
	if isinstance(row, dict) and "schema" in row:
		row = dict(row)
		del row["schema"]
	return row


def document(path, value, write=False):
	"""Apply per-document or per-entry dispatch at the locked file boundary."""
	name = os.path.basename(path)
	if name in DOCUMENTS and isinstance(value, dict):
		return new(name, value) if write else settings(name, value)
	if name in ("procs.json", "command-refusals.json") and isinstance(value, list):
		for row in value:
			check(row, name)
	return value


def lines(path, rows):
	"""Resolve numeric timestamps for readers without changing retained bytes."""
	name = os.path.basename(path)
	if name not in FIELDS:
		return rows
	return [(n, read(name, value), raw) for n, value, raw in rows]


def append(path, rows):
	"""Check existing versions before appending to an independent row stream."""
	name = os.path.basename(path)
	if name not in FIELDS:
		return rows
	try:
		with open(path, "rb") as stream:
			for line in stream:
				if b'"schema"' in line:
					try:
						check(versions.loads(line), name)
					except ValueError:
						continue	# existing torn-line handling
	except FileNotFoundError:
		pass
	return [new(name, row) if isinstance(row, dict) else row for row in rows]
