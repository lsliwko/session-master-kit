#!/usr/bin/env python3
"""Old module name of the ledger for plugins and `_submod("ledger")`: the code lives in the package smk.ledger; every name is exported unchanged."""
import calendar
import datetime
import json
import os
import re
import shutil
import sys
import threading
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
_KL.install()  # the package smk is importable when this file is loaded on its own (plugins, tools)
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

for _name in [n for n in sys.modules if n == "smk.ledger" or n.startswith("smk.ledger.")]:  # one set of ledger modules per loaded ledger.py: it holds the host of its own master
	del sys.modules[_name]
from smk.ledger import host  # noqa: E402

open = PC.text_open  # text files are UTF-8 on every OS (plain open() off Windows)

M = globals().get("M")


def bind(master_mod):
	"""Store the master module MASTER_MOD that provides the shared state (paths, locks, plugin events) to this part."""
	global M
	M = master_mod


host.register(lambda name: getattr(M, name),
              usable=lambda *a, **kw: M._submod("provider_quota").provider_usable(*a, **kw),
              check=lambda *a, **kw: M._submod("agent_messages").check_write(*a, **kw),
              reminders=lambda events: M._submod("agent_messages").reminders(events),
              registry=lambda: M.read_procs())

from smk.ledger.places import (
	ledger_path, ledger_mode, q_path, rel_repo, t_path
)
from smk.ledger.store import (
	_LEDGER_WARNED, read_jsonl, _is_event, ledger_events, project_ids, ledger_damaged_lines, BATCH_SECONDS, ts_now, _LEDGER_LOCK_HELD,
	_LEDGER_THREAD_LOCK, _atomic_write_bytes, _open_read, _ledger_flock_path, _with_ledger_lock, kit_checkout_guard, master_only_write,
	file_claims, claims_transaction, copies_lines
)
from smk.ledger.entries import (
	_q_block, task_ids, tasks_text, _with_tasks, PROJECT_UNDECIDED, project_names, task_project, _named_home_owner, dashboard_task_project, _with_project,
	_task_text, _t_block, AMEND_KEY, _with_amendment, amendment_count, _SIMILAR_SKIP, _words, similar_tasks, editable_task_ids,
	not_started_task_ids, _agent_task_ids, _amend_refusal, q_field, _question_text, q_title, t_num, label_key
)
from smk.ledger.format import (
	parse_tasks, parse_count, agent_key, tasks_with_agent_tokens, fmt_tokens, parse_seconds, fmt_dur, _epoch, T_CATEGORIES, KIND_ALIASES,
	check_choice, kind_category, _num
)
from smk.ledger.timing import (
	task_spans, span_text, tokens_note, IDLE_GAP_SECONDS, merge_intervals, active_seconds, status_activity, _STATUS_PATHS, _status_paths
)
from smk.ledger.token_sums import (
	task_token_summary, task_token_rows, task_token_lines, Q_CATEGORIES, T_OUTCOMES, REWORK_REASONS, WAIT_REASONS, Q_SOURCES, ANSWER_TYPES
)
from smk.ledger.item_facts import (
	progress_states, _asks_author, task_facts, task_wait_seconds, task_facts_text, Q_PROV_FIELDS, q_facts, q_provenance, q_created_text,
	q_facts_text, _insert_after_status
)
from smk.ledger.replay import (
	question_threads, _transcript, _with_question_fields, _set_prompt_default, _new_prompt, ledger_replay, _with_project_id, _open_numbers,
	_raw_open_form, q_num, q_attached_pictures, _with_topic, _with_pictures, _answer_records, PRERELEASE_STATUS, POSTRELEASE_STATUS,
	WAIT_STATUS, is_paused, is_prerelease, is_postrelease, wait_reason, is_held, _release_version, continuous_questions
)
from smk.ledger.views import (
	question_task_waits, _read_markdown, _view_head, _sha_file, _views_file, settle_side_files, view_check, write_view, ledger_hint, _field_date, Q_HEAD, q_load,
	_legacy_q_load, q_save, T_HEAD, t_load, _legacy_t_load, t_save, _write_views
)
from smk.ledger.archive import (
	archived_question_paths, archived_question_events, archived_questions, archived_task_events, _question_releases, _finish_question_releases, task_only_providers,
	task_block_reason
)
from smk.ledger.append import (
	ledger_append, _check_turn, approval_options, _question_events, _picture_snapshot, entry_project, q_find, _record_answer_links,
	_handled_event, _handled_events, t_find, _brief_task_number, _blockable_task, _check_task_wait
)
from smk.ledger.seen import note_printed
from smk.ledger.chat import (
	reply_hint, pending_questions, chat_write, question_bookmarks, set_question_bookmark, set_task_bookmark, set_question_read, set_question_title, _item_event_saved, _project_arg,
	question_snapshot, _validate_pictures, _event_pictures, q_asked_dates, _qt_paths
)
from smk.ledger.history import (
	item_history, item_show, conversations, q_picture_entries, _picture_names, _display_task_block
)
from smk.ledger.task_cmds import (
	_load_model_quality, t_add, _print_similar, t_amend, task_block_info, list_task_waits, t_list, t_status, t_pause, t_resume, t_block,
	t_prerelease, t_postrelease, t_release, t_pause_project, PUSH_LIMIT_DEFAULT, push_limit, pushes_today, push_record, push_check,
	_task_start_epoch, _write_log_size, _current_session_model_provider, t_done
)

# The modules of the rarely used commands (import, statistics) load when their first name is asked for: a process that lists tasks does not read them.
_OWN = {n: m for n, m in sys.modules.items() if n == "smk.ledger" or n.startswith("smk.ledger.")}  # the package modules of this copy of ledger.py
_LAZY = {'ledger_import': 'imports', 'ledger_copies': 'project_history', 'ledger_stats': 'stats', 'task_tokens_add': 'field_cmds', 'resolve_model_id': 'field_cmds', 'item_event': 'field_cmds', '_INT': 'field_cmds', '_USD': 'field_cmds', '_QIDS': 'field_cmds', '_bad_value': 'field_cmds', '_project_scope': 'field_cmds', '_only_provider_arg': 'field_cmds', '_task_override_provider': 'field_cmds', 'only_provider_conflict': 'field_cmds', 'ledger_category': 'field_cmds', 'task_provider_check': 'field_cmds', 'LEDGER_FIELD_CMDS': 'field_cmds', 'ledger_field_cmd': 'field_cmds', 'project_cmd': 'field_cmds', 'item_reopen': 'field_cmds', 'is_unassigned': 'field_cmds', '_task_wait_refs': 'field_cmds', 'q_picture_split': 'question_cmds', 'q_add_pictures': 'question_cmds', 'q_edit': 'question_cmds', 'q_write': 'question_cmds', 'q_scripts': 'question_cmds', 'q_unlabelled_default': 'question_cmds', 'q_add': 'question_cmds', 'q_list': 'question_cmds', 'q_asked': 'question_cmds', 'answer_type': 'question_cmds', 'unhandled_answers': 'question_cmds', 'answer_warning': 'question_cmds', 'print_unhandled_answers': 'question_cmds', 'q_handled': 'question_cmds', 'q_answer': 'question_cmds', 'q_close_idle': 'question_cmds', 't_topic': 'field_cmds', '_notice_answer': 'question_cmds', 'q_review': 'question_cmds', '_waiting_tasks': 'question_cmds', '_print_freed': 'question_cmds'}
_LAZY_LOCK = threading.Lock()


def _load(module):
	"""Import `smk.ledger.MODULE` of this copy of ledger.py (other copies in the process keep their own package modules) and return it."""
	import importlib
	with _LAZY_LOCK:
		other = {n: m for n, m in sys.modules.items() if n == "smk.ledger" or n.startswith("smk.ledger.")}
		for n in other:
			del sys.modules[n]
		sys.modules.update(_OWN)
		try:
			return importlib.import_module("smk.ledger." + module)
		finally:
			for n in [n for n in sys.modules if n == "smk.ledger" or n.startswith("smk.ledger.")]:
				_OWN[n] = sys.modules.pop(n)
			sys.modules.update(other)


host.set_loader(_load)


def __getattr__(name):
	"""PEP 562: the names of the modules that are loaded on first use."""
	if name == "api":
		globals()[name] = _load(name)  # use this master's copy of smk.ledger.api
		return globals()[name]
	module = _LAZY.get(name)
	if module is None:
		raise AttributeError("module %r has no attribute %r" % (__name__, name))
	mod = _load(module)
	for n, m in _LAZY.items():
		if m == module:
			globals()[n] = getattr(mod, n)
	return globals()[name]
