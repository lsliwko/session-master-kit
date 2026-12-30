"""Provider adapters and the registry interface shared by kit modules and plugins."""
import json
import os
import re
import sys
import time

from smk.base import platform_compat as PC
from .files import (  # noqa: F401
	file_lock, keep_damaged, locked_json_update, open_retry, replace_retry, RETRY_SECONDS, _retry_sleep, safe_float, safe_int, sqlite_ro_uri,
	unlink_retry, write_atomic,
)
from .registry import (  # noqa: F401
	canonical_provider, _COMMAND_TOOLS, DEFAULT_EXEMPT_AGENT_TYPES, DEFAULT_MODEL_TIERS, DEFAULT_PRICING, DEFAULT_PROVIDER, _exec_file, _FILE_TOOLS,
	get_provider, instruction_files, iter_providers, _load_providers, local_models, LOCAL_PROVIDERS, memory_indexes, _merged, _metadata, model_installed,
	project_dirs, provider, PROVIDER_DIR, provider_ids, PROVIDER_INSTANCES, PROVIDER_METADATA, _provider_obj, PROVIDERS, providers, review_models,
	synthetic_models, _TOOL_ALIASES,
)
from .detection import (  # noqa: F401
	child_env, cmd_mentions_repo, _cmd_tokens, detect_ollama_models, detect_provider_available, detect_provider_cmd, env_fork_ids, env_provider_hint,
	env_session_ids, env_session_pid, _exe_name, _ipv4_url, is_agent_session_cmd, is_claude_cmd, _is_loopback_host, _norm_local_model, _OL,
	ollama_base_url, ollama_host_setting, ollama_ipv4_only, ollama_model_installed, _OLLAMA_PROBE_CACHE, OLLAMA_PROBE_FAIL_TTL, OLLAMA_PROBE_TTL,
	opencode_selected_model, probe_ollama_models, _probe_ollama_url, process_matches, _RESOLVE_CACHE, resolve_url, rule_complexity, _script_arg,
	_script_stem, service_env, session_activity, session_title,
)
from .environment import (  # noqa: F401
	claim_state_dir, config_file, CONFIG_NAMES, config_paths, configured_project_name, _default_host, default_project_dir, env_project_dir, env_rag_dir,
	env_state_dir, find_project, home_project_name, is_home_or_parent, json5_load, json5_loads, Json5Error, load_config, MACHINE_FOLDER, main_checkout,
	OWNER_FILE, path_inside, _project_config, project_dir, _project_folders, project_id, _project_record, project_registry, shared_state_warning,
	state_dir, state_owner, state_root, store_project_name, temp_folder,
)
from .models import (  # noqa: F401
	family_tier, FAMILY_WORDS, infer_provider_from_model, known_models, KNOWN_PROVIDER_MODELS, MODEL_FAMILIES, model_family, MODEL_SUFFIX_RE,
	model_tier_efforts, model_tiers, parse_model_tier, premium_tier, _REPORTED_TIER_EFFORTS, resolve_model_tier, read_or_keep, saved_settings, self_compaction_on, safety_net, safety_net_least, update_saved_settings, _tier_entries,
	tier_gaps, tier_model_warnings, validate_effort,
)
from .protocol import (  # noqa: F401
	canonical_tool_name, _default_hook_provider, default_protocol, detect_hook_protocol, emit_context_injection, emit_post_tool_noop,
	emit_pre_tool_context, emit_pre_tool_result, emit_stop_reminder, _emitter, _normalize_hook_payload, normalize_hook_payload, NUDGE_TTL_SECONDS,
	pop_antigravity_nudges, pop_nudges, protocol_has, protocol_owner, queue_antigravity_nudge, queue_nudge, repeat_invocation, shell_default,
)
from .discovery import (  # noqa: F401
	claude_projects_dir, cwd_belongs, _CWD_CACHE, discover_sessions, _file_mentions_project, _flush_project_mention_cache, _inside_either, _KNOWN,
	known_project_dirs, _load_project_mention_cache, _PROJ_MENTION_CACHE, _PROJ_MENTION_CACHE_DIRTY, _PROJ_MENTION_CACHE_FILE,
	_project_mention_cache_path, _same_dir, transcript_cwd, transcript_fits_project,
)
from .transcripts import (  # noqa: F401
	agent_transcript_path, context_over_since, detect_transcript_format, has_event_parser, has_session_prefix, has_usage_lines, hook_agent_id,
	_inclusive_input, is_agent_transcript, is_session_key, _iso_to_epoch, last_assistant_text, last_context_tokens, last_model, _last_record,
	last_request_timestamp, parse_antigravity_transcript, parse_codex_transcript, parse_transcript, provider_id_of_format,
	provider_of_format, provider_of_transcript, record_items, _records_newest_first, transcript_agent_id, transcript_read_paths,
)
from .limits import (  # noqa: F401
	AGENT_CAP, AGENT_CAP_ROOM, agent_context_ceiling, narrow_derived_limit, agent_host_args, agent_context_rows, agent_limits, brief_context_limit, BRIEF_CONTEXT_LINE,
	context_limit_missing, context_limits, _CONTEXT_TUNING_MODULE, _context_tuning_module, estimate_usd, HOST_MARGIN, host_window,
	context_bounds, ignored_limits, leftover_limit_keys, min_context_limit, MIN_CONTEXT_LIMIT, model_rates, parse_context_limit, record_guard_event,
	write_1h_extra, write_1h_known, unlisted, price_extra_usd, add_price_extra, mark_unpriced, unpriced, usd_text,
	requires_context_limit, resolve_provider_limits, ROLE_DEFAULT, review_window, role_limit, ROLES,
)
from .facade import attach as _attach  # noqa: E402
from .registry import KIT_DIR as _HERE  # noqa: E402,F401
from .view import View as _Self  # noqa: E402,F401

_G = globals()
_LAZY = ("calendar", "glob", "hashlib", "shutil", "tempfile")	# standard modules that stay readable here without being imported at every start


def __getattr__(name):
	"""Import one of the standard modules in _LAZY on first use."""
	if name == "calendar":
		import calendar
		return calendar
	if name == "glob":
		import glob
		return glob
	if name == "hashlib":
		import hashlib
		return hashlib
	if name == "shutil":
		import shutil
		return shutil
	if name == "tempfile":
		import tempfile
		return tempfile
	raise AttributeError("module %r has no attribute %r" % (__name__, name))


def __dir__():
	"""The names of the module and the lazy standard modules."""
	return sorted(set(globals()) | set(_LAZY))


_attach(sys.modules[__name__])
