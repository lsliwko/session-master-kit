#!/usr/bin/env python3
"""The package smk.ledger: the host registration, the module sizes, the names of the entry file `ledger.py`, separate hosts per loaded copy."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = tkit.kit_dir()
PKG = os.path.join(KIT, "smk", "ledger")
sys.path.insert(0, KIT)
# every top-level name of the one-file ledger of 11.9.0 and its module
NAMES = ['AMEND_KEY', 'ANSWER_TYPES', 'BATCH_SECONDS', 'IDLE_GAP_SECONDS', 'KIND_ALIASES', 'LEDGER_FIELD_CMDS', 'POSTRELEASE_STATUS', 'PRERELEASE_STATUS', 'PROJECT_UNDECIDED', 'PUSH_LIMIT_DEFAULT', 'Q_CATEGORIES', 'Q_HEAD', 'Q_PROV_FIELDS', 'Q_SOURCES', 'REWORK_REASONS', 'T_CATEGORIES', 'T_HEAD', 'T_OUTCOMES', 'WAIT_REASONS', 'WAIT_STATUS', '_INT', '_LEDGER_LOCK_HELD', '_LEDGER_THREAD_LOCK', '_LEDGER_WARNED', '_QIDS', '_SIMILAR_SKIP', '_STATUS_PATHS', '_USD', '_YN', '_agent_task_ids', '_amend_refusal', '_answer_records', '_asks_author', '_atomic_write_bytes', '_bad_value', '_blockable_task', '_brief_task_number', '_check_task_wait', '_check_turn', '_current_session_model_provider', '_display_task_block', '_epoch', '_event_pictures', '_field_date', '_finish_question_releases', '_handled_event', '_handled_events', '_insert_after_status', '_is_event', '_item_event_saved', '_ledger_flock_path', '_legacy_q_load', '_legacy_t_load', '_load_model_quality', '_named_home_owner', '_new_prompt', '_notice_answer', '_num', '_only_provider_arg', '_open_numbers', '_open_read', '_picture_names', '_picture_snapshot', '_print_freed', '_print_similar', '_project_arg', '_project_scope', '_q_block', '_qt_paths', '_question_events', '_question_releases', '_question_text', '_raw_open_form', '_read_markdown', '_record_answer_links', '_release_version', '_set_prompt_default', '_sha_file', '_status_paths', '_t_block', '_task_override_provider', '_task_start_epoch', '_task_text', '_task_wait_refs', '_transcript', '_validate_pictures', '_view_head', '_views_file', '_waiting_tasks', '_with_amendment', '_with_ledger_lock', '_with_pictures', '_with_project', '_with_project_id', '_with_question_fields', '_with_tasks', '_with_topic', '_words', '_write_log_size', 'active_seconds', 'agent_key', 'amendment_count', 'answer_type', 'answer_warning', 'approval_options', 'archived_question_events', 'archived_question_paths', 'archived_questions', 'chat_write', 'check_choice', 'conversations', 'dashboard_task_project', 'editable_task_ids', 'entry_project', 'fmt_dur', 'fmt_tokens', 'is_held', 'is_paused', 'is_postrelease', 'is_prerelease', 'is_unassigned', 'item_event', 'item_history', 'item_reopen', 'item_show', 'kind_category', 'kit_checkout_guard', 'ledger_append', 'ledger_category', 'ledger_damaged_lines', 'ledger_events', 'ledger_field_cmd', 'ledger_hint', 'ledger_import', 'ledger_mode', 'ledger_path', 'ledger_replay', 'ledger_stats', 'list_task_waits', 'master_only_write', 'merge_intervals', 'not_started_task_ids', 'only_provider_conflict', 'parse_count', 'parse_seconds', 'parse_tasks', 'pending_questions', 'print_unhandled_answers', 'progress_states', 'project_cmd', 'project_ids', 'push_check', 'push_limit', 'push_record', 'pushes_today', 'q_add', 'q_add_pictures', 'q_answer', 'q_asked', 'q_asked_dates', 'q_attached_pictures', 'q_created_text', 'q_edit', 'q_facts', 'q_facts_text', 'q_field', 'q_find', 'q_handled', 'q_list', 'q_load', 'q_num', 'q_path', 'q_picture_entries', 'q_picture_split', 'q_provenance', 'q_review', 'q_save', 'q_title', 'q_unlabelled_default', 'question_bookmarks', 'question_snapshot', 'question_task_waits', 'question_threads', 'read_jsonl', 'rel_repo', 'reply_hint', 'resolve_model_id', 'set_question_bookmark', 'set_question_read', 'similar_tasks', 'span_text', 'status_activity', 't_add', 't_amend', 't_block', 't_done', 't_find', 't_list', 't_load', 't_num', 't_path', 't_pause', 't_pause_project', 't_postrelease', 't_prerelease', 't_release', 't_resume', 't_save', 't_status', 'task_block_info', 'task_block_reason', 'task_facts', 'task_facts_text', 'task_ids', 'task_only_providers', 'task_project', 'task_provider_check', 'task_spans', 'task_token_lines', 'task_token_rows', 'task_token_summary', 'task_tokens_add', 'task_wait_seconds', 'tasks_text', 'tasks_with_agent_tokens', 'tokens_note', 'ts_now', 'unhandled_answers', 'view_check', 'wait_reason', 'write_view']


def load():
	"""The ledger module of a master of the kit folder (the master binds itself to it)."""
	import master
	return master._submod("ledger")


class LedgerPackage(unittest.TestCase):
	"""The split of the ledger into modules keeps the old names and the one registration."""

	def test_module_size(self):
		"""Each module of the package has fewer than 600 lines; ledger.py stays a thin entry file."""
		for name in sorted(os.listdir(PKG)):
			if name.endswith(".py"):
				with open(os.path.join(PKG, name), encoding="utf-8") as f:
					self.assertLess(len(f.read().splitlines()), 600, name)
		with open(os.path.join(KIT, "ledger.py"), encoding="utf-8") as f:
			self.assertLess(len(f.read().splitlines()), 200)

	def test_entry_names(self):
		"""The entry file offers every name of the old ledger.py (old plugins and callers use them)."""
		mod = load()
		self.assertEqual([n for n in NAMES if not hasattr(mod, n)], [])

	def test_host_functions(self):
		"""host.up / get / has / submod answer through the registered resolver; an unregistered host is an error."""
		from smk.ledger import host
		old = host._resolver
		try:
			host._resolver = None
			with self.assertRaises(RuntimeError):
				host.up("x")
			host.register(lambda name: {"a": 1}[name] if name in ("a",) else (_ for _ in ()).throw(AttributeError(name)))
			self.assertEqual(host.up("a"), 1)
			self.assertEqual(host.get("b", 5), 5)
			self.assertTrue(host.has("a"))
			self.assertFalse(host.has("b"))
			host.register(lambda name: (lambda n: ("mod", n)) if name == "_submod" else None)
			self.assertEqual(host.submod("q"), ("mod", "q"))
		finally:
			host._resolver = old

	def test_host_belongs_to_the_loaded_copy(self):
		"""The ledger of a master asks that master for the names above its level."""
		mod = load()
		host = mod.ledger_append.__globals__["host"]
		self.assertEqual(host.up("ledger_path"), mod.M.ledger_path)
		self.assertTrue(host.has("read_lock"))


if __name__ == "__main__":
	unittest.main()
