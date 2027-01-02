"""The master.py commands that an agent may run. All other built-in commands write what only the master writes and are refused in an
agent process (and, by the PreToolUse hook, to a sub-agent of a session)."""
import os

from smk.session import master_lock, processes, running, server_client

# what an agent needs: reading the records, its messages, file locks, its brief, waiting, copies, shared machines
ALLOWED = frozenset("""
	help version who am-i status status-all projects post brief brief-check rules file-locks lock-files unlock-files fence
	proc-add proc-wait procs heavy machine wait-load results report tokens stats models recurring code-agents keep-list
	t-show t-list t-history t-trace t-provider-check q-show q-list q-history q-promises ledger-stats ledger-copies after-demo-list push-check
	copy copy-prewarm copy-refresh copies merge-copies merge-patches merge-check merge-memory job-patch next finding batch index-use agent-message agent-device agent-mail
	dashboard perf release-check plugin-api plugins platform-check helper hook-status compact-ready self-compact self-compaction context-tune
	hook agent-hook stop-hook prompt-hook post-hook event-hook session-hook
	git-commit q-action kit-check queue query daily-check disk-use outside exclude-check
""".split())	# the last two refuse an agent themselves
# the subcommands that stay with the master
_MASTER_SUBS = {"daily-check": ("--run",), "outside": ("--apply",), "finding": ("verdict",), "batch": ("start", "delay"), "next": ("add", "reset"),
                "queue": ("start", "stop", "serve", "pause", "resume", "first", "agent", "next", "move", "hold", "release")}
MARKS = ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID")	# set in the processes of a started agent


# every other built-in command of the table (a test holds the two lists against it); names of plugins are not in either
REFUSED = frozenset("""
	ack after-demo after-demo-clear after-demo-watch agent-add agent-done agent-run agent-tell archive archive-state brief-launch caffeine
	claim emergency services close-status demo-open doc-exclude git-gate handover-refresh inbox inbox-wait install listen kit-restore ledger-import maintenance migrate
	optimize push-record scaffold q-add q-answer q-asked q-done q-edit q-handled q-merge q-note q-picture q-read q-reopen q-said q-similar q-split
	q-reply q-topic q-write start-load state-rebuild t-add t-amend t-block t-dep-done t-done t-link
	t-pause t-postrelease t-prerelease t-project t-release t-reopen t-resume t-set t-spend t-status t-tokens t-topic
	workflow write-allow gate person-add person-list person-off gate-log finish
""".split())


def allowed(cmd, args):
	"""True when an agent may run the command CMD with the arguments ARGS. A refused command runs only in the form that master.py
	turns into its help: `CMD --help` (the table row of every refused command has a help flag; a test holds that)."""
	if cmd in REFUSED:
		return args[:1] in (["-h"], ["--help"])
	refused = _MASTER_SUBS.get(cmd, ())
	# a subcommand stands first; an option such as --run counts wherever it stands
	return not any(a in refused and (a.startswith("-") or i == 0) for i, a in enumerate(args))


def text(cmd):
	"""The refusal of CMD."""
	return ("BLOCKED (agent): only the master runs `master.py %s`. Report your wish in your status file or with `master.py post`."
	        % cmd)


def marks():
	"""The variables that mark this process as part of a started agent."""
	return {k: os.environ[k] for k in MARKS if os.environ.get(k)}


def _is_the_master():
	"""True when the session behind this process is not the started agent: it holds the master lock, or it has its own session and
	only got the variables of an agent from the shell that started it."""
	me = processes.session_pid()
	if not me or os.environ.get("SMK_QUEUE_RUN"):	# in a queue job the session variables are those of the service, the marks of who added it
		return False
	lock = master_lock.read_lock() or {}
	if lock.get("pid") == me and processes.owner_state(lock) == "alive" and master_lock.owner_mismatch(lock, me) is None:
		return True
	job = os.environ.get("SMK_AGENT_JOB")
	row = next((e for e in reversed(running.read_procs()) if e.get("kind") == "agent" and e.get("agent") == job), {}) if job else {}
	own, agent = processes.session_ids(me).get("session_id"), row.get("agent_id")
	return bool(own and agent and own != agent and me != row.get("worker_pid"))


is_the_master = _is_the_master	# for the gate's commands


def refusal(cmd, args):
	"""Why this process may not run CMD, else None. The commands that the SMK server runs were checked by their caller."""
	if not marks() or allowed(cmd, args):
		return None
	if os.environ.get(server_client.CHILD_ENV) == "1" or os.environ.get("SESSION_MASTER_DASHBOARD_WRITE") == "1":
		return None
	try:
		if _is_the_master():
			return None
	except (OSError, ValueError):
		pass	# the identity cannot be told: refused
	return text(cmd)


def started_agent():
	"""True in the process of a started agent: it has the variables of an agent start and is not the master session."""
	if not marks():
		return False
	try:
		return not _is_the_master()
	except (OSError, ValueError):
		return True	# the identity cannot be told
