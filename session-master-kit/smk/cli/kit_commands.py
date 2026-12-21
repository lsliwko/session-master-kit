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
	"""projects: the local project registry as JSON, with the hard-rules file, docs and tools folders that apply to each project."""
	if not home.PROJECTS:
		print(json.dumps({"home": {"folder": home.PROJECT}}, indent=2))
		return
	rules = _submod("hard_rules")
	rows = {k: dict(row, hard_rules_path=rules.rules_path(k), docs_path=home.PROJECTS.place(k, "docs"),
	                tools_path=home.PROJECTS.place(k, "tools")) for k, row in home.PROJECTS.rows.items()}
	print(json.dumps(rows, indent=2))


def cmd_plugin_api(name, a):
	"""plugin-api: the plugin API cheat sheet."""
	sys.exit(helptext.plugin_api_cheatsheet())


def cmd_plugins(name, a):
	"""plugins [--check]: loaded, failed and disabled plugins."""
	sys.exit(loader.plugins_cmd("--check" in a))


def cmd_install(name, a):
	"""install PROJECT [--dry-run] [--prune] [--no-self-test]: install or upgrade the kit in a project."""
	rest = [x for x in a if x not in ("--dry-run", "--prune", "--no-self-test")]
	if len(rest) != 1 or rest[0].startswith("-"):
		sys.stderr.write("usage: master.py install PROJECT [--dry-run] [--prune] [--no-self-test]\n")
		if "--rollback" in rest:
			sys.stderr.write("  --rollback was removed. Failed installs still restore automatically.\n")
		else:
			sys.stderr.write("  missing or wrong: PROJECT (the project folder)\n")
		sys.exit(2)
	sys.exit(_submod("installer").install_kit(rest[0], dry="--dry-run" in a, prune="--prune" in a,
	                     self_test="--no-self-test" not in a))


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


def cmd_release_check(name, a):
	"""Read-only developer checks of a release checkout; Git is optional outside this command."""
	import argparse
	import re
	from pathlib import Path
	parser = argparse.ArgumentParser(prog="master.py release-check")
	parser.add_argument("dir", nargs="?", default=".")
	parser.add_argument("--forbid", action="append", default=[], metavar="TERM", help="reject a case-insensitive literal term in checkout text files (repeatable)")
	args = parser.parse_args(a)
	if any(not term.strip() for term in args.forbid):
		parser.error("--forbid requires a non-empty term")
	root = Path(args.dir).expanduser().resolve()
	passed = True

	def report(ok, label):
		nonlocal passed
		passed = passed and ok
		print(("PASS " if ok else "FAIL ") + label)

	def read(relative):
		try:
			return (root / relative).read_text(encoding="utf-8")
		except (OSError, UnicodeError) as ex:
			report(False, f"{relative}: {ex}")
			return ""

	version = read("VERSION").strip()
	installed_version = read("session-master-kit/VERSION").strip()
	report(bool(version) and version == installed_version, "VERSION matches session-master-kit/VERSION")
	banner = re.search(r"(?m)^\*\*Version ([^*\n]+)\*\*", read("README.md"))
	report(bool(version and banner and banner[1] == version), "README.md version banner matches VERSION")
	heading = re.search(r"(?m)^## " + re.escape(version) + r"(?:\s|$)", read("CHANGELOG.md"))
	report(bool(version and heading), "CHANGELOG.md heading for VERSION")

	def git(*argv):
		return subprocess.run(["git", *argv], cwd=str(root), capture_output=True, timeout=30)

	try:
		for diff_args in ((), ("--cached",)):
			result = git("diff", "--check", "--no-ext-diff", "--no-textconv", *diff_args)
			report(result.returncode == 0, "git diff --check" + (" (staged)" if diff_args else ""))
			if result.returncode:
				print((result.stdout + result.stderr).decode("utf-8", "replace").strip())
		if args.forbid:
			result = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
			if result.returncode:
				report(False, "forbidden terms: cannot list checkout files")
			else:
				hits = 0
				terms = [term.casefold() for term in args.forbid]
				for relative in dict.fromkeys(os.fsdecode(p) for p in result.stdout.split(b"\0") if p):
					path = root / relative
					if path.is_symlink() or not path.is_file():
						continue
					try:
						with path.open("rb") as f:
							if b"\0" in f.read(8192):
								continue
							f.seek(0)
							for line_no, line in enumerate(f, 1):
								if any(term in line.decode("utf-8", "replace").casefold() for term in terms):
									print(f"forbidden term: {relative}:{line_no}")
									hits += 1
					except OSError as ex:
						report(False, f"{relative}: {ex}")
				report(hits == 0, f"forbidden terms ({hits} matching lines)")
		else:
			print("SKIP forbidden terms (no --forbid terms supplied)")
	except FileNotFoundError:
		print("SKIP Git checks (Git or checkout folder unavailable)")
		passed = False
	except (OSError, subprocess.TimeoutExpired) as ex:
		report(False, f"Git checks: {ex}")
	sys.exit(0 if passed else 1)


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
