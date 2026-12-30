"""Code-agent detection, build hint and context-cap lines."""
import os
import re
import subprocess

from smk.ledger import access
from smk.agents import registry
from smk.agents import status_files
from smk.session import home
from smk.session import processes
from smk.session import running
from smk.session.home import P
from smk.project import agent_env
from smk.base import platform_compat as PC
from smk.base.flat import submod as _submod
open = PC.text_open  # text files are UTF-8 on every OS


_CODE_EXTS = (".java", ".kt", ".scala", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".cs", ".c", ".cpp", ".h", ".hpp", ".swift", ".m", ".py")


def _agent_texts(e):
	"""Texts of an agent's status file and brief (used to match files and tasks)."""
	out = []
	paths = [status_files.status_abspath(e)]
	if e.get("agent"):
		paths.append(status_files.find_brief(e["agent"], status_files.entry_key(e)) or "")
	for p in paths:
		try:
			with open(p, encoding="utf-8", errors="replace") as f:
				out.append(f.read()[-200000:])
		except Exception:
			pass
	return "\n".join(out)


def _source_names(key):
	"""Pattern of the source file names of project KEY: `tooling.code_exts`, else the common languages."""
	return re.compile(r"[\w$-]+(?:%s)(?![\w])" % "|".join(re.escape(x) for x in home.tooling("code_exts", key) or _CODE_EXTS))


def code_agents(paths=(), key=None):
	"""9.6.0. RUNNING agents (of project KEY when given) whose status file or brief
	names one of PATHS (file name or class name) -> (agent, "touch", names); other RUNNING agents that name any source file with a
	`tooling.code_exts` extension of their project -> (agent, "code", names)."""
	patterns = {}
	names = set()
	for p in paths:
		b = os.path.basename(p)
		names.add(b)
		if len(os.path.splitext(b)[0]) >= 6:
			names.add(os.path.splitext(b)[0])
	out = []
	for e in running.read_procs():
		if e.get("kind") != "agent" or not registry.execution.may_run(e):
			continue
		project = e.get("project_id") or "home"
		if home.PROJECTS and key not in (None, project):	# before the state is read from files and processes
			continue
		if registry.agent_state(e) not in registry.execution.RESERVED:
			continue
		if project not in patterns:
			patterns[project] = _source_names(project)
		txt = _agent_texts(e)
		hit = sorted(n for n in names if re.search(r"(?<![\w$])" + re.escape(n) + r"(?![\w$])", txt))
		if hit:
			out.append((e.get("agent", "?"), "touch", hit[:5]))
		else:
			code = sorted(set(patterns[project].findall(txt)))
			if code:
				out.append((e.get("agent", "?"), "code", code[:3]))
	return out


def build_hint(key=None):
	"""After agent-done (KEY = the project of the agent) / claim (None = every project): no code agent of the project RUNNING and its
	build check (`tooling.build_check`, argv run in the project) says stale (exit 1) -> one line "compile now". Silent when not
	configured, fresh, a code agent still runs, or MASTER_NO_BUILD_CHECK=1."""
	if os.environ.get("MASTER_NO_BUILD_CHECK") == "1":
		return
	for project in ([key] if key else home.PROJECTS.rows) if home.PROJECTS else ["home"]:
		_build_hint(project)


def _build_hint(key):
	"""build_hint() for one project; the lines of an added project start with its key."""
	cmd = home.tooling("build_check", key)
	if not cmd:
		return
	tag = "" if key == "home" else "[%s] " % key
	run = code_agents(key=key)
	if run:
		print(tag + "build: not checked, code agent(s) still RUNNING: %s (compile the main build when the last one finishes)"
		      % ", ".join(a for a, k, n in run[:5]))
		return
	try:	# 9.7.0: an agent nobody registered is invisible to code_agents(); a fresh UNREGISTERED status file may be one editing code
		active = [os.path.splitext(os.path.basename(p))[0] for p, t, quiet, k in status_files.unregistered_status_files()
		          if k == "UNREGISTERED" and not quiet and _may_belong(p, key)]
	except Exception:
		active = []
	if active:
		print(tag + "build: not checked, UNREGISTERED agent status file(s) updated in the last hour: %s (agent-add them, or wait until they "
		      "end with STATUS:, then compile)" % ", ".join(active[:5]))
		return
	try:
		root, env = home.REPO, None
		if home.PROJECTS:
			root, env = home.PROJECTS.folder(key), dict(os.environ, SESSION_MASTER_PROJECT_ID=key)
		env = agent_env.clean(env or os.environ, agent_env.allowed(home.CONFIG, home.PROJECTS, key))[0]
		r = subprocess.run(list(cmd), cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
	except Exception as ex:
		print(tag + "build: check failed to run (%s)" % PC.subprocess_error(ex))
		return
	if r.returncode == 1:
		first = (r.stdout.decode("utf-8", "replace").strip().splitlines() or ["stale"])[0][:160]
		print(tag + "BUILD STALE and no code agent RUNNING -> compile the main build now (%s) | %s" % (home.tooling("build_cmd", key) or "your build", first))


def _may_belong(path, key):
	"""True when the unregistered status file PATH can be of an agent of project KEY: it lies in that project, or at the home, where the
	agents of every project may write theirs."""
	return not home.PROJECTS or home.PROJECTS.of(os.path.join(home.REPO, path)) in (None, "home", key)


def context_cap_installed(prov=None):
	"""9.6.0: True when a hook settings file of the provider object PROV (default: the default provider) names context-cap-hook.py
	(the hook is opt-in)."""
	prov = prov or P.get_provider(P.DEFAULT_PROVIDER)
	for f in (prov.settings_files(home.REPO) if prov else []):
		try:
			with open(f, encoding="utf-8") as fh:
				if "context-cap-hook" in fh.read():
					return True
		except Exception:
			pass
	return False


def context_cap_off():
	"""9.8.0: True when the project config switches the cap off on purpose ("context_cap": false or {"enabled": false})."""
	c = home.CONFIG.get("context_cap")
	if c is False or (isinstance(c, dict) and c.get("enabled") is False):
		return True
	h = home.CONFIG.get("context_cap_hook")	# 9.9.0: "off" (also false / "false" / "no" / "disabled") = no cap on purpose
	return h is False or str(h).strip().lower() in ("off", "false", "no", "disabled")


def context_cap_line():
	"""Print a warning when the session's host lacks the context-cap hook (silent when disabled or for hosts without a
	context-cap example, Provider.CONTEXT_CAP_EXAMPLE)."""
	if context_cap_off():
		return
	prov = P.get_provider(processes.session_provider() or P.DEFAULT_PROVIDER)
	if prov is None or not prov.CONTEXT_CAP_EXAMPLE:	# T80: no nag for hosts that have no context-cap hook
		return
	if not context_cap_installed(prov):
		print("CONTEXT CAP hook NOT installed (no context-cap-hook.py in %s): sub-agents are never told to finish at the cap; "
		      "merge %s of the kit into %s, or set \"context_cap_hook\": \"off\" in the configuration file for no cap" % (", ".join(os.path.relpath(f, home.REPO) if PC.path_under(f, home.REPO) else f
		                                                 for f in prov.settings_files(home.REPO)), prov.CONTEXT_CAP_EXAMPLE, prov.HOOKS_FILE))


def tier_question_lines():
	"""claim: one open question per enabled provider whose tier table lacks a usable model (P.tier_gaps), with a recommendation per tier.

	Enabled providers = general settings "enabled_providers" unless "follow_master_only" (default true) or none is saved: then the
	session's provider. The question's Where field `tier-models:PROVIDER:TIERS` is the key: no second question while one for the
	provider is open, none again for the same tier set once answered. Nothing is configured automatically."""
	settings = P.saved_settings(home.STATE, home.CONFIG)
	saved = [p for p in dict.fromkeys(settings.get("enabled_providers") or []) if p in P.PROVIDERS]
	enabled = [processes.session_provider() or P.DEFAULT_PROVIDER] if settings.get("follow_master_only", True) or not saved else saved
	ledger = access.current(_submod)
	_, opn, ans = ledger.q_load()
	for pid in enabled:
		gaps = P.tier_gaps(pid, home.CONFIG, settings)
		if not gaps:
			continue
		key = "tier-models:%s:%s" % (pid, ",".join(gaps))
		prefix = "tier-models:%s:" % pid
		if any(ledger.q_field(e, "Where").startswith(prefix) for e in opn) or any(ledger.q_field(e, "Where") == key for e in ans):
			continue
		cur = P.model_tiers(home.CONFIG, settings).get(pid) or {}
		rec = "; ".join("%s=%s" % (t, m or "no listed model fits") for t, m in gaps.items())
		now = "; ".join("%s=%s" % (t, cur.get(t) or "unset") for t in gaps)
		text = ("Provider %s has no usable model for tier(s) %s. Which models should it use? (a) use the recommendation: %s; "
		        "(b) keep the current names: %s. To apply (a) set model_tiers.%s in session-master-config.json or in the dashboard "
		        "Providers settings; nothing is set automatically." % (pid, ", ".join(gaps), rec, now, pid))
		ledger.q_add(text, board=pid, where=key, title="Model tiers for %s: %s" % (pid, ", ".join(gaps)),
		      proposed_answers=[dict(id="a", text="use the recommendation: " + rec), dict(id="b", text="keep the current names: " + now)],
		      default="a" if all(gaps.values()) else "b")
