"""Handlers of the commands about the master session: claim, status, who, posts and inbox, hooks, keep-awake, demos, file locks, handover, context."""
import json
import os
import sys

from smk.base.binding import for_master
from smk.upkeep import backup_index, disk_use
from smk.base import signals, timefmt
from smk.agents import demos
from smk.agents import workdirs
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
from smk.cli import checks
from smk.cli import claim
from smk.cli import compact
from smk.cli import context_tune
from smk.cli import options
from smk.cli import status
from smk.cli import table
from smk.pluginhost import loader
from smk.session import file_locks
from smk.session import git_commit
from smk.session import git_gate
from smk.session import handover
from smk.session import home
from smk.session import inbox
from smk.session import keepawake
from smk.session import master_lock
from smk.session import processes
from smk.session import self_compact
from smk.session import write_places
from smk.upkeep import perf


def cmd_claim(name, a):
	"""claim NAME: become master."""
	if len(a) != 1:
		return table.NO_MATCH
	claim.claim(a[0])


def cmd_status(name, a):
	"""status: who is master, and the lines of the plugins."""
	status.status()
	loader.plugin_print("status")


def cmd_who(name, a):
	"""who [--me NAME]: the live master's name. No live master -> the youngest repo session is elected; if that is the caller
	and --me is given, it claims at once. Exit 0 = name printed, 3 = elected but unnamed, 1 = no session."""
	me_name = a[1] if len(a) == 2 and a[0] == "--me" else None
	lock = master_lock.live_lock(record=False)	# read-only: the election is recorded by `claim` or a protected write
	if me_name is None:	# stdout stays the one name line that callers read
		status.print_chats(out=sys.stderr)
	if not lock:
		print("NONE")
		sys.exit(1)
	if processes.owner_state(lock) != "alive":
		print("UNKNOWN (cannot verify master process, retry with host process access)")
		sys.exit(4)
	if not lock.get("name") and me_name and lock["pid"] == processes.session_pid():
		claim.claim(me_name)
		return
	print(master_lock.lock_label(lock))
	if not lock.get("name"):
		print("-> SendMessage the ListAgents row with the most recent 'started' (youngest): "
		      + home.msg("elected"))
		sys.exit(3)


def cmd_git_gate(name, args):
	"""Open a single, time-limited exception to the home Git policy."""
	scope = options._opt(args, "--for", "commit")
	try:
		minutes = int(options._opt(args, "--minutes", "5"))
	except ValueError:
		return table.NO_MATCH
	if args != ["open"] or scope not in ("commit", "push", "both") or minutes < 1:
		return table.NO_MATCH
	git_gate.open_gate(scope, minutes)
	print(f"Home Git gate open for one {scope if scope != 'both' else 'commit or push'} within {minutes} min.")


def cmd_perf(name, args):
	"""perf [--days N] [--json]: the report of the speed log of the dashboard."""
	days, flags = options._opt(args, "--days", "1"), [a for a in args if a == "--json"]
	rest = len(args) - len(flags) - (2 if "--days" in args else 0)
	if rest or not days.isdecimal() or not 1 <= int(days) <= perf.KEEP_DAYS:
		return table.NO_MATCH
	got = perf.report(home.STATE, int(days))
	print(json.dumps(got) if flags else "\n".join(perf.lines(got)))


def cmd_git_commit(name, args):
	"""Commit the named files of a project whose "git" setting is "commit" and push them."""
	if "--" not in args:
		return table.NO_MATCH
	head, paths = args[:args.index("--")], args[args.index("--") + 1:]
	try:
		task, project, repo, message = (options._opt(head, o) for o in ("--task", "--project", "--repo", "--message"))
	except SystemExit:	# an option without its value: the usage line of this command
		return table.NO_MATCH
	flags = set(head)
	number = (task or "").lstrip("Tt")
	if not number.isdigit() or flags - {"--dry-run", "--with-earlier"} or any(v.startswith("--") for v in (project, repo, message) if v):
		return table.NO_MATCH
	git_commit.run(int(number), project, message, paths, "--dry-run" in flags, "--with-earlier" in flags, repo)


def cmd_write_allow(name, args):
	"""List, add or end the places outside docs, tools and code where agents may write because the user asked for it."""
	project, hours = options._opt(args, "--project"), options._opt(args, "--hours", "24")
	remove = "--remove" in args
	args = [a for a in args if a != "--remove"]
	try:
		hours = float(hours)
	except ValueError:
		return table.NO_MATCH
	if not args and not remove:
		for r in write_places.permits():
			print("[%s] %s until %s: %s" % (r["project"], r["path"], timefmt.format_local(r["until"]), r["reason"]))
		return None
	if len(args) != (1 if remove else 2) or args[0].startswith("-"):
		return table.NO_MATCH
	if remove:
		print("Permit ended." if write_places.withdraw(args[0], project) else "No permit for that path.")
	else:
		row = write_places.allow(args[0], args[1], hours, project)
		print("Agents may write %s in project %s until %s." % (row["path"], row["project"], timefmt.format_local(row["until"])))


def cmd_post(name, a):
	"""post --from NAME [--to TARGET] "TEXT": durable copy of a report for the master."""
	a = checks._post_args(a)
	if len(a) < 3 or a[0] != "--from":
		return table.NO_MATCH
	rest = list(a[2:])
	to_target = None
	if len(rest) >= 2 and rest[0] == "--to":
		to_target = rest[1]
		rest = rest[2:]
	if not rest or rest[0].startswith("-"):	# 9.3.0: an unknown flag is a usage error, not the post text
		sys.exit('usage: master.py post --from NAME [--to TARGET] "TEXT"  (unknown flag ' + (rest[0] if rest else "--to") + '; nothing posted)')
	inbox.post(a[1], " ".join(rest), to=to_target)


def cmd_inbox(name, a):
	"""inbox [--for NAME] [--full]: unread posts for the master."""
	rec = a[a.index("--for") + 1] if "--for" in a and a.index("--for") + 1 < len(a) else None
	inbox.inbox(recipient=rec, full="--full" in a)


def _batches_due():
	"""The waiting master is the clock of the batch list; a failure there never ends the wait for posts."""
	try:
		from smk.upkeep import batch	# loaded only by a waiting master
		return batch.pending()
	except Exception as ex:
		print("batch: %s" % ex)
		return []


def cmd_inbox_wait(name, a, due=None):
	"""inbox-wait [--pid N] [--hours H] [--other-after S] [--every S]: end when posts wait and the session is idle."""
	import argparse
	parser = argparse.ArgumentParser(prog="master.py inbox-wait", allow_abbrev=False)
	parser.add_argument("--pid", type=int)
	parser.add_argument("--hours", type=float, default=2.0)
	parser.add_argument("--other-after", type=float)
	parser.add_argument("--every", type=float, default=5.0)
	args = parser.parse_args(a)
	lock = master_lock.read_lock() or {}
	pid = args.pid or lock.get("pid")
	if min(args.hours, args.other_after or 0) < 0 or args.every <= 0:
		sys.exit("usage: master.py inbox-wait [--pid N] [--hours 2] [--other-after S] [--every 5] (--every above 0, no negative times)")
	if not pid:
		sys.exit("inbox-wait: no master pid found; give --pid N")
	provider = lock.get("provider") if not args.pid or args.pid == lock.get("pid") else processes.session_provider()
	sys.exit(inbox.wait_for_posts(pid, provider, args.hours, args.other_after, args.every, due=due or _batches_due, watch=getattr(due, "watch", None)))


def cmd_ack(name, a):
	"""ack N: mark inbox posts up to N as read."""
	if len(a) != 1:
		return table.NO_MATCH
	inbox.ack(int(a[0]))


def cmd_am_i(name, a):
	"""am-i: exit 0 when this session is master (or no live master)."""
	owner = master_lock.master_blocks(processes.session_pid())
	print("yes" if not owner else f"no, master is {owner}")
	sys.exit(0 if not owner else 1)


def cmd_hook(name, a):
	"""hook: the PreToolUse hook; fails open, but retries while the kit files are being replaced."""
	sys.exit(signals.run_hook(name))


def cmd_agent_hook(name, a):
	"""agent-hook: PostToolUse hook on the Agent tool (auto agent-add); fails open."""
	sys.exit(signals.run_hook(name))


def cmd_stop_hook(name, a):
	"""stop-hook: Stop hook (a question without a Q<n> -> reminder); fails open."""
	sys.exit(signals.run_hook(name))


def cmd_prompt_hook(name, a):
	"""prompt-hook: UserPromptSubmit hook (plugin texts); fails open."""
	sys.exit(signals.run_hook(name))


def cmd_post_hook(name, a):
	"""post-hook: PostToolUse hook (plugin callbacks, large-output nudge); fails open."""
	sys.exit(signals.run_hook(name))


def cmd_session_hook(name, a):
	"""session-hook: SessionStart hook; fails open."""
	sys.exit(signals.run_hook(name))


def cmd_event_hook(name, a):
	"""event-hook: observe-only lifecycle events for plugins and compaction; fails open."""
	sys.exit(signals.run_hook(name))


def cmd_caffeine(name, a):
	"""caffeine [MINUTES|stop|status]: the keep-awake process of the master."""
	x = a[0] if a else "60"
	if x == "status":
		keepawake.caffeine_status()
	else:
		minutes = 0 if x == "stop" else float(x)
		if minutes > 0:
			from smk.base import suspension
			suspension.manual_start(home.STATE, "keep-awake")
		keepawake.caffeine(minutes)


def cmd_after_demo(name, a):
	"""after-demo [--pid N] [--from NAME] "COMMAND": queue a command that runs when the open demo is gone."""
	pid = options._opt(a, "--pid")
	owner = options._opt(a, "--from", "master")
	if not a or a[0].startswith("-"):	# 9.3.0 (kit gap 3): `after-demo --list` must not queue "--list" as a command
		sys.exit('usage: master.py after-demo [--pid N] [--from NAME] "command"  (nothing queued; to see the queue: master.py after-demo-list)')
	demos.after_demo_add(" ".join(a), int(pid) if pid else None, owner)


def cmd_after_demo_watch(name, a):
	"""after-demo-watch: internal; the detached watcher that after-demo starts."""
	PC.state_files()	# the watcher runs for hours and keeps the code it has: it loads the package modules it uses now, not after an update replaced them
	demos.after_demo_watch()


def cmd_after_demo_list(name, a):
	"""after-demo-list: the queue of after-demo commands."""
	demos.after_demo_list()


def cmd_after_demo_clear(name, a):
	"""after-demo-clear: empty the after-demo queue."""
	demos.after_demo_clear()


def cmd_demo_open(name, a):
	"""demo-open [--any]: exit 0 when a demo GAME process is open (not just a demo script); prints it."""
	m = demos.busy_matches(games_only="--any" not in a, key=demos.demo_project())
	print(f"open: {m[0][1]}" if m else "none open")
	sys.exit(0 if m else 1)


def cmd_lock_files(name, args):
	"""lock-files JOB PATH... [--session ID]: advisory file claims between agents."""
	if len(args) < 2:
		return table.NO_MATCH
	sid = options._opt(args, "--session")
	file_locks.lock_files(args[0], args[1:], session_id=sid)


def cmd_unlock_files(name, args):
	"""unlock-files JOB [PATH...]: release the file claims of a job."""
	if len(args) < 1:
		return table.NO_MATCH
	file_locks.unlock_files(args[0], args[1:] or None)


def cmd_file_locks(name, args):
	"""file-locks: the advisory file claims."""
	file_locks.file_locks_list()


def cmd_disk_use(name, args):
	"""disk-use [--json]: true disk use of .smk per project and job."""
	disk_use.disk_use("--json" in args)


def cmd_outside(name, args):
	"""outside [--apply]: the work files that lie outside .smk, and what may go of them."""
	if args not in ([], ["--apply"]):
		sys.exit("usage: master.py outside [--apply]")
	disk_use.outside(bool(args))


def cmd_exclude_check(name, args):
	"""exclude-check: is .smk out of the backup, the file index and the editors; exit 1 when something is open."""
	sys.exit(backup_index.exclude_check())


def cmd_keep_list(name, args):
	"""keep-list [--names]: jobs whose work files no cleanup may delete."""
	workdirs.keep_list("--names" in args)


def cmd_start_load(name, args):
	"""start-load [--agents] [--days N]: size of every file loaded at session start."""
	handover.start_load_report(args)


def cmd_rules(name, args):
	"""rules [--project KEY] [--kind K[,K]] [--list]: the hard rules for these kinds of job."""
	from smk.agents import hard_rules
	sys.exit(for_master(hard_rules, _submod).cli(args))


def cmd_handover_refresh(name, args):
	"""handover-refresh [--preview]: generate Running, Waiting and Next from the current project state."""
	from smk.upkeep import handover_render
	for_master(handover_render, _submod).cli(args)


def cmd_fence(name, args):
	"""fence: the current fencing token of the master lock."""
	print(master_lock.current_fence_token())


def cmd_context_tune(name, args):
	"""context-tune [options]: recommended context limits of the master and the sub-agents, per provider."""
	sys.exit(context_tune.context_tune_cmd(args))


def _is_master(session_id):
	"""True when the master claim names session SESSION_ID (the rule of the self-compaction hint)."""
	lock = master_lock.read_lock() or {}
	return bool(session_id and lock.get("name") and str(lock.get("session_id") or lock.get("thread_id")) == session_id)


def cmd_self_compaction(name, args):
	"""self-compaction: "on" or "off", the saved setting (the host mod asks before it compacts).

	With --safety-net --session ID (the session which holds the master claim, else "off"): "SECONDS TOKENS", the quiet time after which the session compacts before its prompt cache runs out and
	the smallest context for that, or "off"."""
	settings = home.P.saved_settings(home.STATE, home.CONFIG)
	if "--safety-net" not in args:
		print("on" if home.P.self_compaction_on(settings) else "off")
		return
	sid = args[args.index("--session") + 1] if "--session" in args[:-1] else ""
	if not _is_master(sid):
		print("off")
		return
	hard = home.P.role_limit("claude", "master", home.CONFIG, settings)["tokens"]
	wanted, minutes, tokens = home.P.safety_net(settings, hard)
	test = os.environ.get("SMK_SAFETY_NET_SECONDS", "")	# for tests: a short time
	seconds = int(test) if test.isdigit() else minutes * 60
	print("%d %d" % (seconds, tokens) if wanted and home.P.self_compaction_on(settings) else "off")


def cmd_self_compact(name, args):
	"""self-compact --provider NAME --session ID: the self-compaction call of a host without a mod."""
	def notes_check(provider, session_id):
		if provider.NAME != "copilot":
			return ""
		from smk.hooks import common, precompact_guard
		from smk.session import master_lock
		data = {"session_id": session_id, "transcript_path": provider._session_path(session_id)}
		if common._holds_master(master_lock.read_lock() or {}, data):
			reasons = common.guard_reasons(data, blocking=True)
			if reasons:
				return precompact_guard.critical_text(reasons)
		return ""

	sys.exit(self_compact.command(args, notes_check))


def cmd_compact_ready(name, args):
	"""compact-ready [--json] [--transcript FILE]: READY or DEFERRED for the hard-limit compaction."""
	sys.exit(compact.compact_ready_cmd(args))
