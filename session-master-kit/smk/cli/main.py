"""Dispatch of the command line: help, plugin commands, the checks and the handler of the command table."""
import os
import re
import sys

from smk.cli import command_errors
from smk.base import platform_compat as PC
from smk.cli import helptext
from smk.cli import options
from smk.cli import table
from smk.pluginhost import loader
from smk.session import agent_commands
from smk.session import home
from smk.session import inbox
from smk.session import keepawake
from smk.session import locking
from smk.session import server_client


def usage_text():
	"""Module help plus the commands of the loaded plugins."""
	try:
		loader.load_plugins()
	except Exception:
		pass
	rows = ["python3 -I session-master-kit/master.py %s%s   # %s (plugin %s)" % (n, (" " + c["args"]) if c["args"] else "", c["help"] or "-",
	        c["rec"]["name"]) for n, c in sorted(loader.PLUGIN_CMDS.items())]
	return helptext._help_text() + (("\nPlugin commands:\n" + "\n".join(rows) + "\n") if rows else "")


def _usage_missing(cmd, a):
	"""(usage line, what is missing) when the arguments of a subcommand are incomplete or wrong, else None."""
	c = table._BY_NAME.get(cmd)
	if c is None or c.check is None:
		return None
	missing = c.check(a)
	return (c.usage, missing) if missing else None


def usage_gate(cmd, args):
	"""Wrong or missing arguments: ONE usage line plus what is missing, exit 2 (not the whole module help)."""
	m = _usage_missing(cmd, list(args))
	if m:
		sys.stderr.write("usage: master.py %s\n  missing or wrong: %s (full help: master.py --help)\n" % m)
		sys.exit(2)


_TASK_LOOP_HINT = "task-loop requires the optional task_progress.py plugin. Check `master.py plugins --check`."


def unknown_command_text(cmd):
	"""One compact line (+ did-you-mean) instead of the whole help dump for an unknown command or wrong arguments."""
	import difflib
	try:
		loader.load_plugins()
	except Exception:
		pass
	known = sorted(set(table.BUILTIN_COMMANDS) | set(loader.PLUGIN_CMDS) | {"help"})
	if cmd in known:
		return "master.py %s: missing or wrong arguments. Try: master.py help %s   (all commands: master.py --help)" % (cmd, cmd)
	if cmd == "task-loop":
		return "master.py: " + _TASK_LOOP_HINT
	close = difflib.get_close_matches(cmd, known, n=3, cutoff=0.6)
	return "master.py: unknown command '%s'.%s All commands: master.py --help" % (cmd, (" Did you mean: " + ", ".join(close) + "?") if close else "")


def help_command(topic=None):
	"""Print focused usage for TOPIC (one subcommand) without dumping full help or forcing agents to read master.py."""
	if not topic:
		print(usage_text())
		return 0
	t = topic.strip().lstrip("-")
	c = table._BY_NAME.get(t)
	if c is not None:
		hits = []
		for key in c.help:
			hits.extend(helptext.HELP[key].split("\n"))
	else:
		hits = []
		capture = False
		for line in usage_text().splitlines():
			if "master.py " in line and re.search(r"(?:master\.py\s+|\|\s+)" + re.escape(t) + r"(?:\b|\s|$)", line):
				hits.append(line)
				capture = True
			elif capture and (line.startswith(" " * 20) or line.startswith("\t")):
				hits.append(line)
			else:
				capture = False
	if t != "hook-status":
		loader.load_plugins()
	if t in loader.PLUGIN_CMDS:
		pc = loader.PLUGIN_CMDS[t]
		line = f"python3 -I {home.KIT_REL}/master.py {t} {pc['args']}   # {pc['help']} (plugin {pc['rec']['name']})"
		if line not in hits:	# usage_text() already lists the commands of loaded plugins
			hits.append(line)
	elif t == "task-loop":
		hits.append(_TASK_LOOP_HINT)
	if not hits:
		print(f"no help entry for '{topic}'. Run `python3 -I {home.KIT_REL}/master.py --help` or `plugin-api`.")
		return 1
	print("\n".join(hits))
	return 0


def tooling_main(cmd, args):
	"""Run the built-in command CMD without the dispatch checks (keep-awake refresh included); True when it ran."""
	c = table._BY_NAME.get(cmd)
	if c is None:
		return False
	return _run(c, list(args))


def _run(c, args):
	"""Refresh the keep-awake process where the command wants it, then call the handler; True unless the arguments fit no form."""
	if c.keep_awake and os.environ.get("MASTER_NO_CAFFEINE") != "1":
		try:
			keepawake.caffeine(60, quiet=True)
		except Exception:
			pass
	return c.handler(c.name, args) is not table.NO_MATCH


def _print_help_of(cmd):
	"""`COMMAND --help`: print the help of COMMAND and exit 0 when there is an entry, else carry on."""
	import contextlib, io
	buf = io.StringIO()
	with contextlib.redirect_stdout(buf):
		rc = help_command(cmd)
	if rc == 0:
		sys.stdout.write(buf.getvalue())
		sys.exit(0)


@command_errors()
def main():
	"""Dispatch the command line: help, plugin commands, then the built-in command table; exit with the command's status."""
	args = sys.argv[1:]
	if not args:
		sys.exit(usage_text())
	cmd = args[0]
	if cmd in ("-h", "--help"):
		print("Session Master Kit " + home.kit_version())
		print(usage_text())
		sys.exit(0)
	c = table._BY_NAME.get(cmd)
	PC.state_files().LOCK_COMMAND = c.name if c else "unknown"
	if len(args) > 1 and args[1] in ("-h", "--help") and (c is None or c.help_flag):	# `COMMAND --help` prints the help, runs nothing
		_print_help_of(cmd)
	if c is not None and c.project_option and "--project" in args:
		key = options._opt(args, "--project")
		lst = None
		if home.CONFIG.get("projects") or "project_aliases" in home.CONFIG:
			from smk.project import names
			lst = names.of(home.CONFIG, home.PROJECT)
		if lst and lst.find(key):
			key = lst.key(key)	# a name or alias selects its folder; a name without one selects the home folder
		if home.PROJECTS and key in home.PROJECTS.rows:
			home.PROJECTS.selected = key
		elif not (lst and key == "home"):
			sys.exit("unknown project: " + str(key) + ("; known: " + ", ".join(lst.known()) if lst else ""))
	if c is not None and not c.hook and (why := agent_commands.refusal(c.name, args[1:])):
		sys.exit(why)
	from smk.base import suspension
	if suspension.active():
		if (cmd in ("brief-launch", "finish", "agent-add", "agent-run", "after-demo", "after-demo-watch", "daily-check", "maintenance", "listen", "task-loop-check")
		        or cmd == "batch" and args[1:2] == ["add"]
		        or cmd == "queue" and args[1:2] in (["start"], ["add"], ["run-agent"], ["agent"], ["next"], ["resume"], ["release"], ["retry"])
		        or cmd == "task-loop" and args[1:2] in (["start"], ["run"])):
			if suspension.marker().parent.is_file():
				sys.exit("Not a directory: %s" % suspension.marker().parent)
			sys.exit(suspension.ERROR)
		if cmd == "q-answer":
			options_before_text = args[:args.index("--")] if "--" in args else args
			if "--revision" not in options_before_text:
				sys.exit("Use q-answer N --revision R -- ANSWER while stopped")
	if c is not None and c.hook:
		locking.LOCK_WAIT = PC.state_files().HOOK_WAIT	# a hook never waits long: it skips its write
	if c is not None and not c.hook and server_client.enabled(cmd, args[1:]):	# a write: the server runs it (one writer)
		sys.exit(server_client.forward(home, args))
	if c is None and cmd in loader.PLUGIN_CMDS and loader.PLUGIN_CMDS[cmd].get("writes") and server_client.enabled(cmd, args[1:], True):
		sys.exit(server_client.forward(home, args))
	if cmd not in ("hook-status", "services", "emergency") and not suspension.active() and "--dry-run" not in args:
		inbox.recover_archive()
	if c is None:
		loader.plugin_report()	# one line per failed/skipped plugin (stderr)
		if cmd in loader.PLUGIN_CMDS:
			PC.state_files().LOCK_COMMAND = cmd.strip()
		if loader.plugin_command(cmd, args[1:]):
			return
		notice = loader.known_plugin_command_notice(cmd)
		if notice:
			print(notice)
			return
		sys.exit(unknown_command_text(cmd))
	if c.report_plugins:
		loader.plugin_report()
	if c.check is not None:
		missing = c.check(list(args[1:]))
		if missing:
			sys.stderr.write("usage: master.py %s\n  missing or wrong: %s (full help: master.py --help)\n" % (c.usage, missing))
			sys.exit(2)
	if not _run(c, list(args[1:])):
		sys.exit(unknown_command_text(cmd))
