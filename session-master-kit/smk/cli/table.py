"""The command table: one row per built-in subcommand. Handlers and checks are named as text (`module:function`) and loaded when the command
runs, so a hook or `version` imports neither."""

from smk.base import flat
from smk.pluginhost import facade


NO_MATCH = object()	# handler result: the arguments fit no form of the command


def _resolve(ref):
	"""A function named as text "module:function" is looked up in its module on every call (a replaced function is seen at once); a function or None stays."""
	if isinstance(ref, str):
		mod, _, func = ref.partition(":")
		return getattr(facade.module(mod, flat.MASTER), func)	# the modules of THIS master, whatever a master loaded later put into sys.modules
	return ref


class Command:
	"""One built-in subcommand of master.py.

	name            the word after master.py
	handler         handler(name, args) -> NO_MATCH | anything else; the table names it as text "module:function", which is imported when the command runs
	usage           one line: the command with its arguments (shown in usage errors)
	help            keys of the HELP blocks that `help NAME` prints (several commands may share a block)
	check           optional (named as text like the handler) check(args) -> what is missing or wrong (text) or None; runs before the handler (usage error, exit 2)
	hook            a hook entry: waits only briefly for locks, has no `--help` form
	report_plugins  print the one-line report of failed plugins first (False: the command is cheap or never loads plugins)
	project_option  accepts `--project NAME` to pick one project of the local registry
	keep_awake      refreshes the keep-awake process of the master before it runs
	help_flag       `NAME --help` prints the help of NAME instead of running it
	"""
	__slots__ = ("name", "_handler", "usage", "help", "_check", "hook", "report_plugins", "project_option", "keep_awake", "help_flag")

	def __init__(self, name, handler, usage, help, check=None, hook=False, report_plugins=True, project_option=False, keep_awake=False,
	             help_flag=True):
		"""Store the fields of one table row."""
		self.name, self._handler, self.usage, self.help, self._check = name, handler, usage, tuple(help), check
		self.hook, self.report_plugins, self.project_option, self.keep_awake = hook, report_plugins, project_option, keep_awake
		self.help_flag = help_flag and not hook

	@property
	def handler(self):
		"""The handler function."""
		return _resolve(self._handler)

	@property
	def check(self):
		"""The check function, or None."""
		return _resolve(self._check)


COMMANDS = (
	Command('install', "smk.cli.kit_commands:cmd_install", 'install PROJECT [--dry-run] [--prune] [--no-self-test]', ('install-intro', 'install'), report_plugins=False),
	Command('migrate', "smk.cli.kit_commands:cmd_migrate", 'migrate [--from DIR] [--update-settings] [--dry-run]', ('install-intro', 'migrate'), report_plugins=False),
	Command('scaffold', "smk.cli.kit_commands:cmd_scaffold", 'scaffold [--project KEY] [--dry-run]', ('scaffold',), report_plugins=False),
	Command('kit-check', "smk.cli.kit_commands:cmd_kit_check", 'kit-check [--self-test]', ('kit-check',), report_plugins=False),
	Command('kit-restore', "smk.cli.kit_commands:cmd_kit_restore", 'kit-restore PATH ... | --all [--dry-run]', ('kit-check',), report_plugins=False),
	Command('emergency', "smk.cli.emergency:command", 'emergency stop|check|resume', ('emergency',), report_plugins=False),
	Command('services', "smk.cli.emergency:command", 'services stop|start NAME', ('services',), report_plugins=False),
	Command('claim', "smk.cli.session_commands:cmd_claim", 'claim NAME', ('claim',), check="smk.cli.checks:_check_claim", keep_awake=True),
	Command('status', "smk.cli.session_commands:cmd_status", 'status', ('status', 'status-all')),
	Command('who', "smk.cli.session_commands:cmd_who", 'who [--me NAME]', ('who',)),
	Command('projects', "smk.cli.kit_commands:cmd_projects", 'projects [check | add NAME [--alias A]... [--folder DIR]]', ('projects',), report_plugins=False),
	Command('am-i', "smk.cli.session_commands:cmd_am_i", 'am-i', ('am-i',)),
	Command('hook', "smk.cli.session_commands:cmd_hook", 'hook', ('hook',), hook=True, report_plugins=False),
	Command('git-gate', "smk.cli.session_commands:cmd_git_gate", 'git-gate open [--for commit|push|both] [--minutes N]', ('git-gate',)),
	Command('perf', "smk.cli.session_commands:cmd_perf", 'perf [--days N] [--json]', ('perf',)),
	Command('git-commit', "smk.cli.session_commands:cmd_git_commit", 'git-commit --task N [--project KEY] [--repo NAME] [--message TEXT] [--dry-run] [--with-earlier] -- PATH...', ('git-commit',)),
	Command('write-allow', "smk.cli.session_commands:cmd_write_allow", 'write-allow [PATH "REASON" [--hours N] | PATH --remove] [--project KEY]', ('write-allow',)),
	Command('post', "smk.cli.session_commands:cmd_post", 'post --from NAME "TEXT"', ('post', 'post-hook'), check="smk.cli.checks:_check_post", project_option=True, keep_awake=True, help_flag=False),
	Command('inbox', "smk.cli.session_commands:cmd_inbox", 'inbox', ('inbox',)),
	Command('inbox-wait', "smk.cli.session_commands:cmd_inbox_wait", 'inbox-wait [--pid N] [--hours 2] [--other-after S] [--every 5]', ('inbox-wait',)),
	Command('listen', "smk.cli.mail_commands:cmd_listen", 'listen [--quiet SECONDS]', ('listen',)),
	Command('agent-tell', "smk.cli.mail_commands:cmd_agent_tell", 'agent-tell JOB "TEXT" | --file F | --list', ('agent-tell',)),
	Command('agent-mail', "smk.cli.mail_commands:cmd_agent_mail", 'agent-mail', ('agent-mail',)),
	Command('ack', "smk.cli.session_commands:cmd_ack", 'ack N', ('ack',), check="smk.cli.checks:_check_ack"),
	Command('doc-exclude', "smk.search.doc_exclusions:cmd_doc_exclude", 'doc-exclude [--undo] docs/a.md docs/b.md', ('doc-exclude',)),
	Command('proc-add', "smk.cli.agent_commands:cmd_proc_add", 'proc-add --from NAME PID "WHAT IT DOES" [--log FILE] [--status FILE]', ('proc-add',), check="smk.cli.checks:_check_proc_add", project_option=True, keep_awake=True),
	Command('agent-add', "smk.cli.agent_commands:cmd_agent_add", 'agent-add --from NAME AGENT "WHAT IT DOES" --status FILE [--task N[,N]] [--device NAME]... [--run-id ID [--worker-pid PID --worker-start START] [--provider P] [--model M] [--effort LEVEL]] [--est DURATION] [--context-limit N|research|max|max-window] [--work-dir DIR | --no-work-dir]', ('agent-add',), check="smk.cli.checks:_check_agent_add", project_option=True, keep_awake=True),
	Command('agent-device', "smk.cli.agent_commands:cmd_agent_device", 'agent-device JOB NAME|--clear', ('agent-device',)),
	Command('agent-message', "smk.cli.agent_commands:cmd_agent_message", 'agent-message send JOB "TEXT"', ('agent-message',)),
	Command('index-use', "smk.cli.agent_commands:cmd_index_use", 'index-use [JOB] [--json]', ('index-use',)),
	Command('agent-run', "smk.cli.agent_commands:cmd_agent_run", 'agent-run JOB BRIEF_FILE [--provider P] [--model M] [--effort LEVEL] [--root DIR] [--task N] [--kind K] [--length short|long] [--limit MINUTES | --no-runtime-limit] [--startup-timeout SECONDS] [--run-id ID]', ('agent-run',), project_option=True),
	Command('agent-done', "smk.cli.agent_commands:cmd_agent_done", 'agent-done AGENT [--force] [--run-id ID] [--tokens N] [--model M] [--kind K] [--task N[,N]] [--seconds S | --duration-ms MS] [--result good|fixed|partial|bad] [--rework N] [--note TEXT]', ('agent-done',), check="smk.cli.checks:_check_agent_done"),
	Command('finish', "smk.cli.agent_commands:cmd_finish", 'finish JOB --patch FILE [--result TEXT]', ('finish',), check="smk.cli.checks:_check_job_first", keep_awake=True),
	Command('models', "smk.cli.agent_commands:cmd_models", 'models [--kind K] [--json]', ('models',)),
	Command('tokens', "smk.cli.agent_commands:cmd_tokens_report", 'tokens [--days D]', ('tokens',), check="smk.cli.checks:_check_tokens", project_option=True),
	Command('procs', "smk.cli.agent_commands:cmd_procs", 'procs [--all]', ('procs',)),
	Command('proc-wait', "smk.cli.agent_commands:cmd_proc_wait", 'proc-wait [PID ...] [--file F --match REGEX] [--timeout SECONDS]', ('proc-wait',), check="smk.cli.checks:_check_proc_wait", keep_awake=True),
	Command('after-demo', "smk.cli.session_commands:cmd_after_demo", 'after-demo [--pid N] [--from NAME] "COMMAND"', ('after-demo', 'after-demo-list', 'after-demo-watch'), check="smk.cli.checks:_check_after_demo", keep_awake=True),
	Command('after-demo-clear', "smk.cli.session_commands:cmd_after_demo_clear", 'after-demo-clear', ('after-demo-list',)),
	Command('after-demo-list', "smk.cli.session_commands:cmd_after_demo_list", 'after-demo-list', ('after-demo-list',)),
	Command('demo-open', "smk.cli.session_commands:cmd_demo_open", 'demo-open [--any]', ('after-demo-list',)),
	Command('q-add', "smk.cli.item_commands:cmd_q_add", 'q-add --title T [--newlines] [--topic LABEL [--new-topic]] [--approval [--all-pictures]] [--picture PATH ...] [--board B] [--where "x,y"] [--asked D] [--default a|TEXT] [--supersedes N] [--allow-trigger] [--action LABEL SCRIPT] [--no-button-check WHY] [--no-answer-needed] [--] "QUESTION"', ('q-add',)),
	Command('q-picture', "smk.cli.item_commands:cmd_q_picture", 'q-picture N PATH [PATH ...]', ('q-picture',), check="smk.cli.checks:_check_q_picture"),
	Command('q-edit', "smk.cli.item_commands:cmd_q_edit", 'q-edit N [--newlines] [--title T] [--default D] [--project NAME] [--text "QUESTION"] [--picture PATH ...] [--add-picture PATH ...]', ('q-edit',)),
	Command('q-answer', "smk.cli.item_commands:cmd_q_answer", 'q-answer N [--newlines] "ANSWER" [--date YYYY-MM-DD]', ('q-list',), check="smk.cli.checks:_check_q_number_text"),
	Command('q-said', "smk.cli.item_commands:cmd_q_said", 'q-said N "WORDS"', ('q-list',), check="smk.cli.checks:_check_q_number_text"),
	Command('q-asked', "smk.cli.item_commands:cmd_q_asked", 'q-asked N', ('q-list',), check="smk.cli.checks:_check_q_number"),
	Command('q-done', "smk.cli.item_commands:cmd_q_done", 'q-done N [REASON]', ('q-list',), check="smk.cli.checks:_check_q_number"),
	Command('q-list', "smk.cli.item_commands:cmd_q_list", 'q-list [--all|--master] [--full]', ('q-list',)),
	Command('q-promises', "smk.cli.item_commands:cmd_q_promises", 'q-promises [--project NAME]', ('q-list',)),
	Command('q-handled', "smk.cli.item_commands:cmd_q_handled", 'q-handled N[,N] [NOTE]', ('q-handled',)),
	Command('q-reply', "smk.cli.item_commands:cmd_q_chat", 'q-reply N [--newlines] [--project NAME] [--ask [--default a|TEXT]] [--picture PATH ...] [--note] [--task N[,N]] [--clear-buttons] [--no-button-check WHY] [--no-answer-needed] [--allow-trigger] [--] "RESPONSE"', ('q-reply',), check="smk.cli.checks:_check_q_reply"),
	Command('q-reopen', "smk.cli.item_commands:cmd_reopen", 'q-reopen N [--newlines] [--default TEXT] [--no-answer-needed] [--picture PATH ...] ["DETAILS"]', ('q-reopen',), check="smk.cli.checks:_check_q_reopen"),
	Command('q-action', "smk.cli.item_commands:cmd_q_action", "q-action N (--clear | --action 'LABEL' SCRIPT [ARGS...] ...)", ('q-action',)),
	Command('q-write', "smk.cli.item_commands:cmd_q_write", 'q-write N [--replace] [--newlines] [--ask] [--default a|TEXT] [--picture PATH ...] [--project NAME] [--note] [--task N[,N]] [--clear-buttons] [--no-button-check WHY] [--no-answer-needed] [--allow-trigger] [--] "TEXT"', ('q-write',), check="smk.cli.checks:_check_q_reply"),
	Command('q-merge', "smk.cli.item_commands:cmd_q_merge", 'q-merge OPEN MERGED', ('q-merge',)),
	Command('q-split', "smk.cli.item_commands:cmd_q_split", 'q-split N [--title T] [--newlines] [--] "TEXT"', ('q-merge',)),
	Command('q-similar', "smk.cli.item_commands:cmd_q_similar", 'q-similar N [M "REASON" | M --remove]', ('q-merge',)),
	Command('q-topic', "smk.cli.item_commands:cmd_q_topic", 'q-topic [--project NAME] | q-topic N "LABEL" [--new-topic] | q-topic --merge OLD NEW [--project NAME]', ('q-topic',)),
	Command('q-read', "smk.cli.item_commands:cmd_q_read", 'q-read N [--undo]', ('q-read',)),
	Command('ledger-import', "smk.cli.item_commands:cmd_ledger_import", 'ledger-import', ('q-show',)),
	Command('ledger-stats', "smk.cli.item_commands:cmd_ledger_stats", 'ledger-stats', ('q-show',)),
	Command('ledger-copies', "smk.cli.item_commands:cmd_ledger_copies", 'ledger-copies [--check | --restore OUT [--only KEY]]', ('ledger-copies',)),
	Command('state-rebuild', "smk.cli.item_commands:cmd_state_rebuild", 'state-rebuild --to FOLDER', ('state-rebuild',)),
	Command('q-history', "smk.cli.item_commands:cmd_history", 'q-history N', ('q-show',)),
	Command('q-show', "smk.cli.item_commands:cmd_show", 'q-show N [--full]', ('q-show',), check="smk.cli.checks:_check_q_show"),
	Command('t-history', "smk.cli.item_commands:cmd_history", 't-history N', ('q-show',)),
	Command('t-reopen', "smk.cli.item_commands:cmd_reopen", 't-reopen N', ('q-show',)),
	Command('t-show', "smk.cli.item_commands:cmd_show", 't-show N', ('q-show',), check="smk.cli.checks:_check_t_one"),
	Command('t-trace', "smk.cli.item_commands:cmd_t_trace", 't-trace N [--md|--json]', ('q-show',)),
	Command('t-add', "smk.cli.item_commands:cmd_t_add", 't-add --title T [--source S] [--only-provider P] [--on DEPENDENCIES | --after DEPENDENCIES] [--question N] "TASK"', ('t-add',)),
	Command('t-topic', "smk.cli.item_commands:cmd_t_topic", 't-topic N "LABEL" [--new-topic]', ('t-topic',)),
	Command('t-done', "smk.cli.item_commands:cmd_t_done", 't-done N[,N] "RESULT" [--date YYYY-MM-DD] [--checks TEXT] [--open TEXT] [--kept docs/file.md --consolidated docs/source.md ...] [--run-id ID]', ('t-list',), check="smk.cli.checks:_check_t_done"),
	Command('t-list', "smk.cli.item_commands:cmd_t_list", 't-list [--all | --state open] [--full | --flat] [--paused | --active] [--no-prerelease] [--only-provider P]', ('t-list', 't-list-2')),
	Command('t-status', "smk.cli.item_commands:cmd_t_status", 't-status N "STATUS TEXT"', ('t-list',), check="smk.cli.checks:_check_t_number_text"),
	Command('t-amend', "smk.cli.item_commands:cmd_t_amend", 't-amend N "EXTRA INSTRUCTIONS"', ('t-amend',), check="smk.cli.checks:_check_t_amend"),
	Command('t-pause', "smk.cli.item_commands:cmd_t_pause", 't-pause N[,N] [N ...] [REASON]', ('t-pause',)),
	Command('t-resume', "smk.cli.item_commands:cmd_t_pause", 't-resume N[,N] [N ...]', ('t-pause',)),
	Command('t-dep-done', "smk.cli.item_commands:cmd_t_dep_done", 't-dep-done N KEY', ('t-dep-done',)),
	Command('t-block', "smk.cli.item_commands:cmd_t_block", 't-block N --on "Q416,T271,version 11.5.0" [NOTE]', ('t-block',)),
	Command('t-postrelease', "smk.cli.item_commands:cmd_t_postrelease", 't-postrelease N [NOTE]', ('t-prerelease',)),
	Command('t-prerelease', "smk.cli.item_commands:cmd_t_prerelease", 't-prerelease N [NOTE]', ('t-prerelease',)),
	Command('t-release', "smk.cli.item_commands:cmd_t_release", 't-release [--project NAME]', ('t-prerelease',), report_plugins=False),
	Command('t-project', "smk.cli.item_commands:cmd_project_label", 't-project N[,N] NAME', ('t-list-2',)),
	Command('t-tokens', "smk.cli.item_commands:cmd_t_tokens", 't-tokens N[,N] TOKENS [--seconds S] [--model M] [--agent A] [--kind K] [--note TEXT]', ('t-tokens',)),
	Command('t-provider-check', "smk.cli.item_commands:cmd_t_provider_check", 't-provider-check --provider P N[,N]', ('t-set',)),
	Command('t-set', "smk.cli.item_commands:cmd_ledger_field", 't-set N --category C', ('t-set', 'fields')),
	Command('t-spend', "smk.cli.item_commands:cmd_ledger_field", 't-spend N --usd X [--provider P] [--requests R] [--redos K]', ('t-set',)),
	Command('t-link', "smk.cli.item_commands:cmd_ledger_field", 't-link N [--q N[,N]] [--demo ID] [--review PATH]', ('t-link',)),
	Command('report', "smk.cli.item_commands:cmd_report", 'report [--daily|--weekly|--monthly|--days D] [--by task|category|kind|model|provider|kit|activity|tool|file|questions|estimates] [--metric tokens|time|usd] [--top N] [--md] | report --baseline FROM..TO --current FROM..TO', ('report',)),
	Command('brief', "smk.cli.agent_commands:cmd_brief", 'brief JOB [--provider P] [--model M] [--effort LEVEL] [--context-limit N|research|max|max-window] [--context-reason TEXT] [--model-reason TEXT] [--fable-reason TEXT] [--board B] [--from OWNER] [--no-register] [--continues JOB2] [--task N[,N]] [--register-only | --write FILE | --out FILE] [--kind K[,K]] [--length short|long] [--copy [SOURCE] | --no-copy] [--continue]', ('brief', 'brief-2', 'brief-check', 'brief-launch'), check="smk.cli.checks:_check_job_first", project_option=True, keep_awake=True),
	Command('rules', "smk.cli.session_commands:cmd_rules", 'rules [--project KEY] [--kind K[,K]] [--list]', ('rules',), project_option=True),
	Command('brief-check', "smk.cli.agent_commands:cmd_brief_check_launch", 'brief-check JOB [--file FILE]', ('brief-check',), check="smk.cli.checks:_check_job_first"),
	Command('brief-launch', "smk.cli.agent_commands:cmd_brief_check_launch", 'brief-launch JOB [--file FILE] [--provider P] [--length short|long]', ('brief-launch',), check="smk.cli.checks:_check_job_first"),
	Command('keep-list', "smk.cli.session_commands:cmd_keep_list", 'keep-list [--names]', ('keep-list',)),
	Command('disk-use', "smk.cli.session_commands:cmd_disk_use", 'disk-use [--json]', ('disk-use',)),
	Command('outside', "smk.cli.session_commands:cmd_outside", 'outside [--apply]', ('outside',)),
	Command('exclude-check', "smk.cli.session_commands:cmd_exclude_check", 'exclude-check', ('exclude-check',)),
	Command('close-status', "smk.cli.agent_commands:cmd_close_status", 'close-status --all "REASON" [--min-hours H] [--dry]', ('close-status', 'close-status-2'), check="smk.cli.checks:_check_close_status"),
	Command('q-note', "smk.cli.item_commands:cmd_q_note", 'q-note N[,N]', ('q-note',)),
	Command('code-agents', "smk.cli.agent_commands:cmd_code_agents", 'code-agents [FILE ...]', ('code-agents',)),
	Command('workflow', "smk.cli.agent_commands:cmd_workflow", 'workflow [RUN N]', ('workflow',)),
	Command('status-all', "smk.cli.agent_commands:cmd_status_all", 'status-all [--full]', ('status-all',)),
	Command('archive', "smk.cli.agent_commands:cmd_archive", 'archive JOB [JOB ...] [--keep-dir] | archive --orphaned-before DATE [--keep-dir]', ('archive', 'archive-state'), check="smk.cli.checks:_check_archive"),
	Command('start-load', "smk.cli.session_commands:cmd_start_load", 'start-load [--agents] [--days N]', ('start-load',)),
	Command('handover-refresh', "smk.cli.session_commands:cmd_handover_refresh", 'handover-refresh [--preview|--add-block]', ('handover-refresh',)),
	Command('archive-state', "smk.cli.agent_commands:cmd_archive_state", 'archive-state [--older-than DAYS] [--dry-run] [--only inbox,ledger,stats,procs,files]', ('archive-state',)),
	Command('agent-hook', "smk.cli.session_commands:cmd_agent_hook", 'agent-hook', ('agent-hook',), hook=True, report_plugins=False),
	Command('stop-hook', "smk.cli.session_commands:cmd_stop_hook", 'stop-hook', ('stop-hook',), hook=True, report_plugins=False),
	Command('prompt-hook', "smk.cli.session_commands:cmd_prompt_hook", 'prompt-hook', ('prompt-hook',), hook=True, report_plugins=False),
	Command('post-hook', "smk.cli.session_commands:cmd_post_hook", 'post-hook', ('post-hook',), hook=True, report_plugins=False),
	Command('event-hook', "smk.cli.session_commands:cmd_event_hook", 'event-hook', ('session-hook',), hook=True, report_plugins=False),
	Command('hook-status', "smk.install.master_hooks:cmd_hook_status", 'hook-status [--host HOST] [--host-report FILE] [--json]', ('hook-status',), report_plugins=False),
	Command('session-hook', "smk.cli.session_commands:cmd_session_hook", 'session-hook', ('session-hook',), hook=True, report_plugins=False),
	Command('file-locks', "smk.cli.session_commands:cmd_file_locks", 'file-locks', ('lock-files',)),
	Command('lock-files', "smk.cli.session_commands:cmd_lock_files", 'lock-files JOB PATH... [--session ID]', ('lock-files',), project_option=True),
	Command('unlock-files', "smk.cli.session_commands:cmd_unlock_files", 'unlock-files JOB [PATH...]', ('lock-files',), project_option=True),
	Command('fence', "smk.cli.session_commands:cmd_fence", 'fence', ('fence',)),
	Command('caffeine', "smk.cli.session_commands:cmd_caffeine", 'caffeine [MINUTES|stop|status]', ('caffeine',), check="smk.cli.checks:_check_caffeine"),
	Command('dashboard', "smk.cli.kit_commands:cmd_dashboard", 'dashboard [--port N] [--json]', ('dashboard',)),
	Command('after-demo-watch', "smk.cli.session_commands:cmd_after_demo_watch", 'after-demo-watch', ('after-demo-watch',)),
	Command('version', "smk.cli.kit_commands:cmd_version", 'version', ('version',)),
	Command('release-check', "smk.cli.kit_commands:cmd_release_check", 'release-check [DIR] [--forbid TERM]...', ('release-check',), report_plugins=False),
	Command('help', "smk.cli.kit_commands:cmd_help", 'help [CMD]', ('help',), report_plugins=False, help_flag=False),
	Command('plugin-api', "smk.cli.kit_commands:cmd_plugin_api", 'plugin-api', ('plugin-api',), report_plugins=False),
	Command('stats', "smk.cli.kit_commands:cmd_stats", 'stats [show|record|backfill|summary [--days N]|daily [--days N] [--peak T]|brief|agent-tokens AGENT]', ('stats',)),
	Command('push-check', "smk.cli.item_commands:cmd_push_check", 'push-check [--limit N]', ('push-record',)),
	Command('push-record', "smk.cli.item_commands:cmd_push_record", 'push-record HASH', ('push-record',)),
	Command('context-tune', "smk.cli.session_commands:cmd_context_tune", 'context-tune [--json] [--dry-run] [--ledger FILE] [--apply PROVIDER:master|agent] [--apply-host | --apply-claude [--only ITEM[,ITEM]]] [--settings FILE]', ('context-tune',)),
	Command('compact-ready', "smk.cli.session_commands:cmd_compact_ready", 'compact-ready [--json] [--self] [--transcript FILE]', ('compact-ready',)),
	Command('self-compact', "smk.cli.session_commands:cmd_self_compact", 'self-compact', ('self-compact',), report_plugins=False),
	Command('self-compaction', "smk.cli.session_commands:cmd_self_compaction", 'self-compaction', ('self-compaction',), report_plugins=False),
	Command('copies', "smk.cli.agent_commands:cmd_copies", 'copies [--overlap]', ('copy',)),
	Command('copy', "smk.cli.agent_commands:cmd_copies", 'copy JOB [--source DIR] [--dest DIR]', ('copy', 'copy-refresh')),
	Command('copy-prewarm', "smk.cli.agent_commands:cmd_copy_prewarm", 'copy-prewarm JOB... [--source DIR]', ('copy-prewarm',)),
	Command('copy-refresh', "smk.cli.agent_commands:cmd_copies", 'copy-refresh JOB [--target DIR] [--keep-both] [--write-markers]', ('copy-refresh',)),
	Command('merge-copies', "smk.cli.agent_commands:cmd_copies", 'merge-copies JOB... [--target DIR] [--test CMD | --no-test] [--test-end] [--dry-run] [--force] [--keep-both] [--verbose] [--no-memory]', ('merge-copies',)),
	Command('job-patch', "smk.copies.job_patch:cli", 'job-patch base JOB SOURCE | job-patch make JOB [FILE.patch] | job-patch check JOB', ('job-patch',), report_plugins=False),
	Command('merge-patches', "smk.copies.patches:cli", 'merge-patches TARGET PATCH... [--forbid TERM]... [--dry-run] [--no-memory] [--into NEWDIR [--export FILE]]', ('merge-patches',), report_plugins=False),
	Command('merge-check', "smk.copies.joining:check_cli", 'merge-check TARGET PATCH...', ('merge-check',), report_plugins=False),
	Command('merge-memory', "smk.copies.merge_memory:cli", 'merge-memory list | show ID | forget ID | learn NEWDIR RESULT', ('merge-memory',), report_plugins=False, project_option=True),
	Command('next', "smk.upkeep.next_version:cli", 'next show | add PATCH | reset', ('next',), report_plugins=False, project_option=True),
	Command('finding', "smk.upkeep.findings:cli", 'finding add FILE --job REVIEW_JOB | verdict ID[,ID] accepted|rejected "REASON" | list [--task N] [--job JOB]', ('finding',), report_plugins=False, project_option=True),
	Command('gate', "smk.gate.serve:cli", 'gate --person NAME', ('gate',), report_plugins=False),
	Command('person-add', "smk.gate.people:cli", 'person-add NAME --role reader --project KEY[,KEY] --key-file FILE [--since YYYY-MM-DD]', ('gate',)),
	Command('person-list', "smk.gate.people:cli", 'person-list', ('gate',)),
	Command('person-off', "smk.gate.people:cli", 'person-off NAME', ('gate',)),
	Command('gate-log', "smk.gate.people:cli", 'gate-log [--person NAME]', ('gate',)),
	Command('query', "smk.upkeep.query:cli", 'query "SELECT ..." [--json | --csv] | query --views [--json]', ('query',), report_plugins=False),
	Command('batch', "smk.upkeep.batch:cli", 'batch [add JOB [--task N[,N]] [--patch FILE] [--urgent] | start --now | delay MINUTES [REASON]]', ('batch',), report_plugins=False, project_option=True),
	Command('optimize', "smk.cli.kit_commands:cmd_optimize", 'optimize [--list|--dry-run|--apply|--undo]', ('optimize',)),
	Command('results', "smk.cli.agent_commands:cmd_results", 'results [JOB] [--run N]', ('results',)),
	Command('recurring', "smk.cli.kit_commands:cmd_recurring", 'recurring [list]', ('recurring',)),
	Command('maintenance', "smk.cli.kit_commands:cmd_maintenance", 'maintenance [--dry-run] [--part NAME[,NAME]]', ('maintenance',)),
	Command('daily-check', "smk.cli.kit_commands:cmd_daily_check", 'daily-check [--all] [--run]', ('daily-check',)),
	Command('wait-load', "smk.cli.agent_commands:cmd_wait_load", 'wait-load LIMIT', ('wait-load',)),
	Command('heavy', "smk.cli.agent_commands:cmd_machine_runs", 'heavy run [--what TEXT] [--minutes N] [--quiet] [--wait SECONDS | --no-wait] -- COMMAND... | start|end|list', ('heavy', 'heavy-2')),
	Command('machine', "smk.cli.agent_commands:cmd_machine_runs", 'machine [--json]', ('machine',)),
	Command('queue', "smk.cli.agent_commands:cmd_queue", 'queue add|agent|next|status|show|log|wait|cancel|finish|retry|first|move|hold|release|pause|resume|machines|test|start|stop', ('queue',)),
	Command('helper', "smk.cli.kit_commands:cmd_helper", 'helper status [--json]', ('helper',)),
	Command('platform-check', "smk.cli.kit_commands:cmd_platform_check", 'platform-check', ('platform-check',)),
	Command('plugins', "smk.cli.kit_commands:cmd_plugins", 'plugins [--check]', ('plugins',), report_plugins=False),
)


BUILTIN_COMMANDS = frozenset(c.name for c in COMMANDS)	# names a plugin may not take


_BY_NAME = {c.name: c for c in COMMANDS}
