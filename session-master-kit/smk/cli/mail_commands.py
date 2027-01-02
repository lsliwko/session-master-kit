"""Commands of the master's messages to running agents: listen, agent-tell, agent-mail (table.py)."""
import os
from pathlib import Path
import sys

from smk.base.binding import for_master
from smk.agents import listening
from smk.agents import mailbox
from smk.base import flat
from smk.pluginhost import facade
from smk.session import agent_asks, batching, home, inbox, listener, master_lock, processes


def cmd_listen(name, a):
	"""listen [--quiet SECONDS] [inbox-wait options]: run as a background call of the master."""
	from smk.session import services
	from smk.base import suspension
	if suspension.active():
		sys.exit(suspension.ERROR)
	session_commands, starts = (facade.module(m, flat.MASTER) for m in ("smk.cli.session_commands", "smk.jobqueue.starts"))	# only here: the other commands start without them
	args, quiet = list(a), str(listening.QUIET)
	if "--quiet" in args:
		at = args.index("--quiet")
		if at + 1 >= len(args):
			sys.exit("usage: master.py listen [--quiet SECONDS] [--pid N] [--hours 12] [--every 5]")
		quiet = args[at + 1]
		del args[at:at + 2]
	lock = master_lock.read_lock() or {}
	provider = home.P.get_provider(lock.get("provider"))
	watch, broken = listening.Watch(bool(provider) and provider.MASTER_WAKE == "background"), []
	try:
		watch.quiet = float(quiet)
	except ValueError:	# inbox-wait refuses it
		pass
	# an agent report is given once: only the master may take it
	mine = not os.environ.get("SMK_AGENT_JOB") and not master_lock.master_blocks(processes.session_pid())
	if "--automatic" in args:
		args.remove("--automatic")
	elif mine and services.held("listener"):
		suspension.manual_start(home.STATE, "listener")
	if suspension.active() or services.held("listener"):
		sys.exit(suspension.ERROR if suspension.active() else "listener stopped on purpose")
	pid = lock.get("pid")
	if mine and pid:
		other = listener.acquire(pid)
		if other:
			print("a listener runs already (pid %s): not started" % other)
			sys.exit(5)
		watch.collect = listener.setting("collect_seconds")
		watch.busy = lambda: home.P.session_activity(pid, lock.get("provider")) == "busy"

		def before(reported):
			now, unread = inbox.waiting_posts(pid)
			inbox.deliver(pid, now, unread, reported)
		watch.before, watch.stopped_by = before, starts.stopped_by

	def due():
		if mine and pid and listener.superseded():
			print("another listener took over")
			sys.exit(0)
		started = session_commands._batches_due()
		if not started and mine:
			try:
				watch.tick()
			except Exception as exc:	# the posts must still arrive
				if not broken:
					broken.append(1)
					print("agent watch: %s: %s" % (type(exc).__name__, exc), flush=True)
		return started

	due.watch = watch if mine else None	# posts that wake take along what the watch holds
	try:
		session_commands.cmd_inbox_wait("listen", ["--hours", "12", "--other-after", quiet] + args, due=due)
	except listening.Report:
		batching.count("inbox-wait")
	finally:
		if mine and pid:
			listener.release()
			if listener.missing():
				print("LISTENER ENDED: start it again now, as a background call: %s" % listener.COMMAND, flush=True)


def cmd_agent_mail(name, a):
	"""agent-mail: a running agent reads the messages of the master (its work folder is named by SMK_AGENT_WORK)."""
	work = os.environ.get("SMK_AGENT_WORK")
	if a or not work:
		sys.exit("usage: master.py agent-mail (inside an agent run)")
	mailbox.take(mailbox.box_of(work), print, "read by the agent")


def cmd_agent_tell(name, a):
	"""agent-tell JOB "TEXT" | JOB --file F | JOB --list: a message of the master to a running agent."""
	usage = 'usage: master.py agent-tell JOB "TEXT" | JOB --file F | JOB --list'
	if len(a) < 2 or a[0].startswith("-"):
		sys.exit(usage)
	job, rest = a[0], a[1:]
	from smk.agents import agent_messages as agent_messages_module
	agent_messages = for_master(agent_messages_module, flat.submod)
	entry = agent_messages._entry(job)
	if entry is None:
		sys.exit("agent-tell: no agent job %s is registered, nothing sent" % job)
	work = entry.get("work_dir")
	box = mailbox.box_of(work) if work else None
	if rest == ["--list"]:
		rows = mailbox.listing(box) if box and box.is_dir() else []
		print("\n".join(rows) if rows else "no messages for %s" % job)
		return
	if os.environ.get("SMK_AGENT_JOB"):
		sys.exit("agent-tell: only the master sends messages (this is agent %s)" % os.environ["SMK_AGENT_JOB"])
	owner = master_lock.master_blocks(processes.session_pid())
	if owner:
		sys.exit("agent-tell: only the master sends messages, master is %s" % owner)
	if rest[0] == "--file" and len(rest) == 2:
		try:
			text = Path(rest[1]).read_text(encoding="utf-8-sig")
		except (OSError, ValueError) as exc:
			sys.exit("agent-tell: cannot read %s: %s" % (rest[1], exc))
	elif len(rest) == 1 and not rest[0].startswith("--"):
		text = rest[0]
	else:
		sys.exit(usage)
	run = mailbox.run_of(box) if box else ""
	first, entry = entry, agent_messages._entry(job) or {}	# after the token: a newer token means the run above has ended
	if entry.get("run_id") != first.get("run_id") or entry.get("mail_run") not in (None, run):
		sys.exit("agent-tell: %s ended meanwhile and a new run began, nothing sent" % job)
	if not agent_asks.alive(entry):
		sys.exit("agent-tell: %s does not run as a process of its own, nothing sent (a native sub-agent: master.py agent-message)" % job)
	provider = flat.MASTER.P.get_provider(flat.MASTER.P.canonical_provider(entry.get("provider")))
	way = provider.AGENT_MAIL if provider else ""
	if not way or not box or not (box / "new").is_dir():
		sys.exit("agent-tell: %s has no mailbox (not started by agent-run, or before the mailbox), nothing sent" % job)
	try:
		sent = mailbox.send(box, text, run, agent=job, by=(master_lock.read_lock() or {}).get("name") or "master")
	except (ValueError, OSError) as exc:
		sys.exit("agent-tell: %s" % exc)
	ended = mailbox.run_of(box) != run or not agent_asks.alive(agent_messages._entry(job) or {})
	if ended and _withdrawn(box, sent):
		sys.exit("agent-tell: %s ended meanwhile, the message was NOT delivered" % job)
	print("sent to %s; it arrives %s%s (check: master.py agent-tell %s --list)" % (
		job, "after its next tool call or at its end" if way == "hook" else "when the agent next reads its mailbox",
		", else in a follow-up run when this one ends well" if entry.get("followups")
		else "; if the run ends first it is NOT delivered", job))


def _withdrawn(box, sent):
	"""True when the message SENT was still unread and is now taken back: what is reported as not delivered never arrives later."""
	for folder in ("new", "late"):
		try:
			os.unlink(box / folder / sent)
			return True
		except FileNotFoundError:
			pass
	return False
