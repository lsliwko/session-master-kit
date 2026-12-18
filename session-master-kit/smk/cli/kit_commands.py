"""Handlers of the commands about the kit itself: install, plugins, projects, help, version, dashboard, maintenance."""
import json
import os
import subprocess
import sys

from smk.agents import results
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
from smk.cli import helptext
from smk.cli import main
from smk.pluginhost import loader
from smk.session import home
from smk.session.home import P


def cmd_projects(name, a):
	"""projects: the local project registry as JSON."""
	print(json.dumps(home.PROJECTS.rows if home.PROJECTS else {"home": {"folder": home.PROJECT}}, indent=2))


def cmd_plugin_api(name, a):
	"""plugin-api: the plugin API cheat sheet."""
	sys.exit(helptext.plugin_api_cheatsheet())


def cmd_plugins(name, a):
	"""plugins [--check]: loaded, failed and disabled plugins."""
	sys.exit(loader.plugins_cmd("--check" in a))


def cmd_install(name, a):
	"""install PROJECT [--dry-run] [--prune] [--no-self-test] [--rollback]: install or upgrade the kit in a project."""
	rest = [x for x in a if x not in ("--dry-run", "--prune", "--no-self-test", "--rollback")]
	if len(rest) != 1 or rest[0].startswith("-"):
		sys.stderr.write("usage: master.py install PROJECT [--dry-run] [--prune] [--no-self-test] [--rollback]\n  missing or wrong: PROJECT (the project folder)\n")
		sys.exit(2)
	sys.exit(_submod("installer").install_kit(rest[0], dry="--dry-run" in a, prune="--prune" in a,
	                     self_test="--no-self-test" not in a, rollback="--rollback" in a))


def cmd_migrate(name, a):
	"""migrate [--from DIR] [--update-settings] [--dry-run]: move an older install into this folder."""
	rest = [x for x in a if x not in ("--dry-run", "--update-settings")]
	src = None
	if rest[:1] == ["--from"] and len(rest) == 2:
		src = rest[1]
	elif rest:
		sys.stderr.write("usage: master.py migrate [--from DIR] [--update-settings] [--dry-run]\n  missing or wrong: %s\n" % " ".join(rest))
		sys.exit(2)
	sys.exit(_submod("installer").migrate(src, update_settings="--update-settings" in a, dry="--dry-run" in a))


def cmd_help(name, a):
	"""help [CMD]: the focused usage of one subcommand, or the whole help."""
	sys.exit(main.help_command(a[0] if a else None))


def cmd_version(name, a):
	"""version: the kit version."""
	print(home.kit_version())


def cmd_stats(name, a):
	"""stats [show|record|summary|brief|agent-tokens ...]: no arguments = record the newest session + a 3-line summary."""
	results.run_stats(a or ["brief"])


def cmd_platform_check(name, a):
	"""platform-check: self-test of the OS helpers; exit 0 = all OK."""
	sys.exit(_submod("installer").platform_check())


def cmd_dashboard(name, args):
	"""dashboard [--port N] [--json]: the web dashboard server; --json prints one snapshot and ends."""
	dash = os.path.join(home.KIT_DIR, "dashboard.py")
	# 10.8.1: the one-shot mode (--json) is time-boxed ($MASTER_DASHBOARD_TIMEOUT, default 120 s) so a hung snapshot
	# cannot hold the caller's pipes forever; the server mode runs until stopped.
	one_shot = "--json" in args
	try:
		limit = float(os.environ.get("MASTER_DASHBOARD_TIMEOUT") or 120) if one_shot else None
	except ValueError:
		limit = 120.0
	env = P.child_env(home.PROJECT, home.STATE)
	if not P.env_state_dir():  # Passing the resolved state alone would isolate the dashboard from machine registration.
		env["SESSION_MASTER_STATE_ROOT"] = P.state_root()
	try:
		rc = subprocess.run([sys.executable, "-I", dash] + args, timeout=limit, env=env).returncode
	except subprocess.TimeoutExpired:
		sys.exit("dashboard: no result after %s (MASTER_DASHBOARD_TIMEOUT); stopped" % PC.format_seconds(limit))
	sys.exit(rc)


def cmd_ci_timings_import(name, args):
	"""ci-timings-import JOBS.json [JOBS.json ...]: add exported CI job durations to the dashboard."""
	_submod("run_history").import_ci(args)


def cmd_helper(name, args):
	"""helper status | ask | index: the optional local helper LLM."""
	sys.exit(_submod("helper_llm").cli(args, home.CONFIG, home.STATE, home.PROJECT))


def cmd_optimize(name, args):
	"""optimize [--list|--dry-run|--apply|--undo]: system optimisations of the session start."""
	sys.exit(_submod("system_optimisations").cli(args))


def cmd_recurring(name, args):
	"""recurring [list] | dry-run [ID] | run ID: recurring task nudges of the task loop."""
	sys.exit(_submod("recurring_nudges").cli(args))


def cmd_maintenance(name, args):
	"""maintenance [--dry-run] [--part NAME[,NAME]]: the periodic maintenance parts by hand."""
	sys.exit(_submod("maintenance").cli(args))
