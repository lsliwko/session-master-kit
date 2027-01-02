"""Provider-neutral master session lock for supported AI coding assistants in one project (help: master.py --help; the command table: smk/cli/table.py)."""
import os
import sys
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL
_KIT = globals().get("_KIT", _KL.KIT_DIR)
# A package inventory import must not evict the running master's modules or replace its callbacks.
_entry = __name__ != "smk.cli.master_entry"
if _entry:
	# One set of service modules per master: a master loaded later in the same process must not take over the modules of an earlier one.
	_SERVICE = ("smk.session", "smk.agents", "smk.pluginhost", "smk.hooks", "smk.cli", "smk.base.flat", "smk.base.signals")
	for _pkg in ("smk.base", "smk.session", "smk.agents", "smk.pluginhost", "smk.hooks", "smk.cli"):  # a package keeps its submodules as attributes, also after sys.modules lost them
		_pm = sys.modules.get(_pkg)
		for _leaf, _val in list(vars(_pm).items()) if _pm else ():
			if isinstance(_val, type(sys)) and (_pkg + "." + _leaf).startswith(_SERVICE):
				delattr(_pm, _leaf)
	for _name in [n for n in sys.modules if n.startswith(_SERVICE)]:
		_parent, _, _leaf = _name.rpartition(".")
		del sys.modules[_name]
		if hasattr(sys.modules.get(_parent), _leaf):
			delattr(sys.modules[_parent], _leaf)
from smk import project as _project  # noqa: E402,F401  (a name of master since 10.9; the record is built by smk.session.home, after the providers registered their hosts)
from smk.base import flat, signals  # noqa: E402
from smk.base.errors import KitError, UnknownProject  # noqa: E402

if _entry:
	flat.KL, flat.KIT = _KL, _KIT
from smk.pluginhost.facade import attach_facade, resolve as _resolve, stand_in  # noqa: E402


def __getattr__(name):
	"""PEP 562: reads before a loader attached the facade; afterwards the names of this master's own modules."""
	return _resolve(name, flat.MASTER)



if _entry:
	flat.stand_in = stand_in
_SUBMODS = flat.MODS
from smk.pluginhost import names as _names  # noqa: E402

_SUBMOD_EXPORTS, _LAZY_FUNCS = _names.SUBMOD_EXPORTS, _names.LAZY_FUNCS
_submod = flat.submod


def _token_totals_lines(*args):
	"""Use one calculation for report commands and the dashboard."""
	from smk.dashboard import metrics_runs as metrics
	return metrics.token_totals_lines(metrics.token_totals(*args))


def _nudge_rows(config, settings):
	"""Resolve reminder settings without loading maintenance code on startup."""
	from smk.upkeep import nudges
	return nudges.rows(config, settings)


def _task_progress_api():
	"""Reuse the registered task loop's API for daily maintenance."""
	from smk.pluginhost import loader
	record = next((r for r in loader.loaded_plugins() if r.get("task_progress")), None)
	return loader.PluginAPI(record) if record else None


def _services():
	"""Services of the master above the session layer: the dashboard, then those of the loaded plugins."""
	from smk.dashboard import service
	from smk.jobqueue import service as queue
	from smk.pluginhost import loader
	return [service.SERVICE, queue.service()] + [svc for rec in loader.loaded_plugins() for svc in rec.get("services") or ()]


def _dispatch_event(event, **fields):
	"""Refresh project hooks before claim listeners start background work."""
	if event == "master_claim":
		try:
			from smk.install.master_hooks import refresh
			refresh(fields)
		except Exception as exc:
			print("Master hook refresh or inbox delivery failed: %s" % exc, file=sys.stderr)
	__getattr__("plugin_event")(event, **fields)


def _agent_next(job, project, work, since, refused=None):
	from smk.upkeep import next_version
	return next_version.at_agent_done(job, project, work, since, refused)


def _patch_problem(job, work):
	from smk.copies import job_patch
	return job_patch.problem(job, work)


if _entry:
	signals.register(event=_dispatch_event, show=lambda *a, **k: __getattr__("plugin_print")(*a, **k),
	                 nudge_rows=_nudge_rows, task_progress_api=_task_progress_api,
	                 lines=lambda *a, **k: __getattr__("plugin_lines")(*a, **k), commands=lambda: __getattr__("BUILTIN_COMMANDS"),
	                 hook=lambda name: _run_hook(name), totals=_token_totals_lines,
	                 agent_next=_agent_next, services=_services, patch_problem=_patch_problem)	# looked up at call time: a replaced name reaches every caller
	_me = sys.modules.get(__name__)
	if _me is not None and vars(_me) is globals():  # run as a script or registered by its loader; a loader that uses spec() attaches the facade after exec_module
		attach_facade(_me, eager=__name__ != "__main__")

# Hook commands run from here without the command table (`hook` retries while the kit is replaced, the others fail open).
HOOKS = {"hook": ("before_tool", "pre_tool_hook"), "agent-hook": ("agent", "agent_hook"), "stop-hook": ("stop", "stop_hook"),
         "prompt-hook": ("prompt", "prompt_hook"), "post-hook": ("after_tool", "post_hook"), "session-hook": ("session_start", "session_hook"),
         "event-hook": ("events", "event_hook")}


def _from_subagent():
	"""True when the hook input names a sub-agent; read only when the hook cannot check the call. The input stays to be read again."""
	import io
	import json
	try:
		raw = sys.stdin.buffer.read()
		sys.stdin = io.TextIOWrapper(io.BytesIO(raw), encoding=sys.stdin.encoding, errors=sys.stdin.errors)
		data = json.loads(raw)
		return bool(data.get("agent_id") or data.get("agentId"))
	except Exception:
		return False


def _run_hook(name):
	"""Run the selected hook with the short lock deadline, without loading the command table."""
	from smk.base import suspension
	if suspension.active() and name not in ("hook", "session-hook"):
		return 0
	from importlib import import_module
	project = os.environ.get("SESSION_MASTER_PROJECT_ID") if name == "hook" else None
	try:
		from smk.session import home, locking	# raises when the projects are not valid
		if name == "hook":
			from smk.project import config
			# the master goes on: it has to correct the configuration
			if config.unreadable() and (project not in (None, "", "home") or _from_subagent()):
				raise ValueError("configuration file cannot be read: " + ", ".join(config.unreadable()))
			if project not in (None, "", "home") and not home.PROJECTS:
				raise UnknownProject("unknown project: " + project)
	except Exception as ex:	# UnknownProject, or projects that are not valid (a wrong pattern, a link that now leads into another project)
		if not (project or name == "hook" and _from_subagent()):
			raise
		reason = "SESSION_MASTER_PROJECT_ID" if isinstance(ex, UnknownProject) else "the configured projects cannot be used"
		print("BLOCKED: %s (%s)" % (ex, reason), file=sys.stderr)	# a guard without its project cannot allow anything
		return 2
	from smk.hooks import entry
	from smk.base import platform_compat
	sf = platform_compat.state_files()
	locking.LOCK_WAIT = sf.HOOK_WAIT
	sf.LOCK_COMMAND = name if name in HOOKS else "unknown"
	mod, func = HOOKS[name]
	try:
		handler = getattr(import_module("smk.hooks." + mod), func)
	except Exception:
		rc = entry.fail_open(name)
		if name != "hook":
			return rc
		print("BLOCKED: the safety check 'hook' cannot load. Try again; if it stays, run the installer of the kit again.", file=sys.stderr)
		return 2
	return entry.run(handler)


def _run():
	"""Dispatch hook calls directly and all other commands through the CLI."""
	if len(sys.argv) == 2 and sys.argv[1] in HOOKS:
		sys.exit(_run_hook(sys.argv[1]))
	if len(sys.argv) == 3 and sys.argv[1] == "hook-server":	# the hook process of the SMK server (smk/hooks/served.py)
		from smk.hooks import served
		sys.exit(served.zygote(_KIT, int(sys.argv[2])))
	if sys.argv[1:2] == ["gate"]:	# without the command table's preamble: no plugins, server or keep-awake
		from smk.gate import serve
		sys.exit(serve.main(sys.argv[2:]))
	from smk.cli import main
	return main.main()


if __name__ == "__main__":
	from smk.base import platform_compat as _platform_compat
	try:
		_run()
	except _platform_compat.state_files().LockTimeout as ex:
		sys.exit("ERROR: %s" % ex)
	except OSError as ex:
		import errno
		from smk.session import home
		if ex.errno not in (errno.EACCES, errno.EPERM, errno.EROFS) or not ex.filename or not home.P.path_inside(str(ex.filename), home.STATE):
			raise
		sys.exit("ERROR: the state folder %s cannot be written (%s): make it writable, or point SESSION_MASTER_DIR or \"state_dir\" to a folder that is" % (home.STATE, ex.strerror))
