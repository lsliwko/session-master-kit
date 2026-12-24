#!/usr/bin/env python3
"""Multi-provider adapter layer for session-master-kit: the provider registry (package `providers`).

This package holds every provider file: base.py (the Provider interface), one <id>.py per provider, and this module, the entry point of
the registry. The code of the registry lives in the package `smk.providers` (registry, detection, environment, models, protocol, discovery,
transcripts, limits, files); this file loads it and re-exports its names, so kit modules, plugins and tests keep reading them here. Modules
import it as `providers` or load this file by path (providers/__init__.py); provider files are loaded by path too and reach the shared
helpers as `self.P.<name>`. A name assigned on this module also reaches the module of the package that holds it.

Supports: Claude Code, Gemini / Antigravity, GPT / Codex, Cursor, Windsurf / Cascade,
Cline / Roo Code, OpenCode, Aider, GitHub Copilot CLI, Kiro / Amazon Q, Kimi Code, and Ollama / local OpenAI-compatible.

Python 3.8+ standard library only. Keeps Claude Code 100% backward compatible while enabling:
  - Process, CLI, and environment detection across all 12 coding-agent providers
  - Hook wire-protocol auto-detection, tool-call normalization, and native response formatting
  - Transcript discovery and parsing (Claude JSONL, Antigravity `transcript.jsonl`, Gemini CLI JSON, Codex/GPT JSONL)
  - Provider-aware model tiering (`top`, `mid`, `light`, `deep`) and neutral environment variable aliases
"""
import json
import os
import re
import sys
import time

def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
if hasattr(_KL, "install"):
	_KL.install()	# `import smk.project` needs the package finder, also when platform_compat was loaded before
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platform_compat.py"), shared=True)


class _OwnPackage(object):
	"""Import finder for smk.providers and its modules: they come from the folder of THIS file, so every kit folder that loads this file
	gets its own set of modules (its own registry), while the rest of the package smk stays the one of the process."""

	def __init__(self, kit):
		"""Use this kit's package finder for provider imports."""
		self.inner = _KL.PackageFinder(kit)

	def find_spec(self, name, path=None, target=None):
		"""Spec of smk.providers or one of its modules in this kit folder, else None."""
		return self.inner.find_spec(name) if name == "smk.providers" or name.startswith("smk.providers.") else None


for _name in [n for n in sys.modules if n == "smk.providers" or n.startswith("smk.providers.")]:
	del sys.modules[_name]
_FINDER = _OwnPackage(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.meta_path.insert(0, _FINDER)

from smk.providers.files import (  # noqa: F401
	file_lock, keep_damaged, locked_json_update, open_retry, replace_retry, RETRY_SECONDS, _retry_sleep, safe_float, safe_int, sqlite_ro_uri,
	unlink_retry, write_atomic,
)
from smk.providers.registry import (  # noqa: F401
	canonical_provider, _COMMAND_TOOLS, DEFAULT_EXEMPT_AGENT_TYPES, DEFAULT_MODEL_TIERS, DEFAULT_PRICING, DEFAULT_PROVIDER, _exec_file, _FILE_TOOLS,
	get_provider, instruction_files, iter_providers, _load_providers, local_models, LOCAL_PROVIDERS, memory_indexes, _merged, _metadata, model_installed,
	project_dirs, provider, PROVIDER_DIR, provider_ids, PROVIDER_INSTANCES, PROVIDER_METADATA, _provider_obj, PROVIDERS, providers, review_models,
	synthetic_models, _TOOL_ALIASES,
)
from smk.providers.detection import (  # noqa: F401
	child_env, cmd_mentions_repo, _cmd_tokens, detect_ollama_models, detect_provider_available, detect_provider_cmd, env_fork_ids, env_provider_hint,
	env_session_ids, env_session_pid, _exe_name, _ipv4_url, is_agent_session_cmd, is_claude_cmd, _is_loopback_host, _norm_local_model, _OL,
	ollama_base_url, ollama_host_setting, ollama_ipv4_only, ollama_model_installed, _OLLAMA_PROBE_CACHE, OLLAMA_PROBE_FAIL_TTL, OLLAMA_PROBE_TTL,
	opencode_selected_model, probe_ollama_models, _probe_ollama_url, process_matches, _RESOLVE_CACHE, resolve_url, rule_complexity, _script_arg,
	_script_stem, service_env, session_activity, session_title,
)
from smk.providers.environment import (  # noqa: F401
	claim_state_dir, config_file, CONFIG_NAMES, config_paths, configured_project_name, _default_host, default_project_dir, env_project_dir, env_rag_dir,
	env_state_dir, find_project, home_project_name, is_home_or_parent, json5_load, json5_loads, Json5Error, load_config, MACHINE_FOLDER, main_checkout,
	OWNER_FILE, path_inside, _project_config, project_dir, _project_folders, project_id, _project_record, project_registry, shared_state_warning,
	state_dir, state_owner, state_root, store_project_name, temp_folder,
)
from smk.providers.models import (  # noqa: F401
	family_tier, FAMILY_WORDS, infer_provider_from_model, known_models, KNOWN_PROVIDER_MODELS, MODEL_FAMILIES, model_family, MODEL_SUFFIX_RE,
	model_tier_efforts, model_tiers, parse_model_tier, premium_tier, _REPORTED_TIER_EFFORTS, resolve_model_tier, read_or_keep, saved_settings, self_compaction_on, update_saved_settings, _tier_entries,
	tier_gaps, tier_model_warnings, validate_effort,
)
from smk.providers.protocol import (  # noqa: F401
	canonical_tool_name, _default_hook_provider, default_protocol, detect_hook_protocol, emit_context_injection, emit_post_tool_noop,
	emit_pre_tool_context, emit_pre_tool_result, emit_stop_reminder, _emitter, _normalize_hook_payload, normalize_hook_payload, NUDGE_TTL_SECONDS,
	pop_antigravity_nudges, pop_nudges, protocol_has, protocol_owner, queue_antigravity_nudge, queue_nudge, repeat_invocation, shell_default,
)
from smk.providers.discovery import (  # noqa: F401
	claude_projects_dir, cwd_belongs, _CWD_CACHE, discover_sessions, _file_mentions_project, _flush_project_mention_cache, _inside_either, _KNOWN,
	known_project_dirs, _load_project_mention_cache, _PROJ_MENTION_CACHE, _PROJ_MENTION_CACHE_DIRTY, _PROJ_MENTION_CACHE_FILE,
	_project_mention_cache_path, _same_dir, transcript_cwd, transcript_fits_project,
)
from smk.providers.transcripts import (  # noqa: F401
	agent_transcript_path, context_over_since, detect_transcript_format, has_event_parser, has_session_prefix, has_usage_lines, hook_agent_id,
	_inclusive_input, is_agent_transcript, is_session_key, _iso_to_epoch, last_assistant_text, last_context_tokens, last_model, _last_record,
	last_request_timestamp, parse_antigravity_transcript, parse_codex_transcript, parse_gemini_cli_transcript, parse_transcript, provider_id_of_format,
	provider_of_format, provider_of_transcript, record_items, _records_newest_first, transcript_agent_id,
)
from smk.providers.limits import (  # noqa: F401
	AGENT_CAP, AGENT_CAP_ROOM, agent_context_ceiling, agent_host_args, agent_context_rows, agent_limits, brief_context_limit, BRIEF_CONTEXT_LINE,
	context_limit_missing, context_limits, _CONTEXT_TUNING_MODULE, _context_tuning_module, estimate_usd, HOST_MARGIN, host_window,
	context_bounds, ignored_limits, leftover_limit_keys, min_context_limit, MIN_CONTEXT_LIMIT, model_rates, parse_context_limit, record_guard_event,
	write_1h_extra, write_1h_known, unlisted, price_extra_usd, add_price_extra, mark_unpriced, unpriced, usd_text,
	requires_context_limit, resolve_provider_limits, ROLE_DEFAULT, role_limit, ROLES,
)
from smk.providers.facade import attach as _attach  # noqa: E402
from smk.providers.registry import KIT_DIR as _HERE  # noqa: E402,F401
from smk.providers.view import View as _Self  # noqa: E402,F401
sys.meta_path.remove(_FINDER)
del _FINDER

_G = globals()
_LAZY = ("calendar", "glob", "hashlib", "shutil", "tempfile")	# standard modules that stay readable here without being imported at every start


def __getattr__(name):
	"""Import one of the standard modules in _LAZY on first use."""
	if name in _LAZY:
		import importlib
		return importlib.import_module(name)
	raise AttributeError("module %r has no attribute %r" % (__name__, name))


def __dir__():
	"""The names of the module and the lazy standard modules."""
	return sorted(set(globals()) | set(_LAZY))


def attach_facade(module):
	"""Called by kit_loader.load with the module object: assignments and deletions then also reach the modules of the package."""
	_attach(module)


_me = sys.modules.get(__name__)
if _me is not None and vars(_me) is globals():
	_attach(_me)
del _me
