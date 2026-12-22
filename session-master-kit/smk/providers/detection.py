"""Detection of the provider in use: commands, environment variables, running processes and the paths of its state."""
import os

from smk.base import platform_compat as PC
from smk.providers.registry import DEFAULT_PROVIDER, PROVIDERS, PROVIDER_METADATA, _provider_obj, get_provider, model_installed, provider, providers


# ---- Ollama: the code lives in providers/ollama.py; these are the public names other kit modules, plugins and tests use ----
# Without providers/ollama.py (a trimmed kit copy) the registry still loads: probes answer "unavailable", the rest raises when called.
_OL = provider("ollama")
OLLAMA_PROBE_TTL = getattr(_OL, "_OLLAMA_PROBE_TTL", 60)
OLLAMA_PROBE_FAIL_TTL = getattr(_OL, "_OLLAMA_PROBE_FAIL_TTL", 15)
_OLLAMA_PROBE_CACHE = getattr(_OL, "_OLLAMA_PROBE_CACHE", {})	# url -> (time, status, models); the same dict the provider uses
_RESOLVE_CACHE = getattr(_OL, "_RESOLVE_CACHE", {})	# host name -> (time, IPv4 address or None); the same dict the provider uses


def _norm_local_model(name):
	"""Return NAME lower-cased and stripped, without a trailing ':latest' (the form Ollama model names are compared in)."""
	return _OL._norm_local_model(name)


def ollama_model_installed(model_name, installed_models):
	"""Return True if MODEL_NAME matches any name in INSTALLED_MODELS (treating :latest as optional)."""
	return model_installed("ollama", model_name, installed_models)


def detect_ollama_models(timeout=0.5):
	"""Best-effort list of locally installed Ollama model names (empty list if Ollama is not running).

	Honors SESSION_MASTER_OLLAMA_MODELS (comma-separated, empty string = none) for deterministic tests.
	"""
	status, models = probe_ollama_models(timeout=timeout)
	return models


def ollama_host_setting():
	"""Return the Ollama host the kit should talk to, or None for the local default (see provider_ollama)."""
	return _OL._host_setting()


def ollama_base_url(value=None):
	"""Client URL of the Ollama server: VALUE, else ollama_host_setting(), else http://127.0.0.1:11434 (see provider_ollama)."""
	return _OL._base_url(value)


def probe_ollama_models(timeout=0.5, *, report_timeout=False):
	"""Return available, empty or unavailable. Setup checks can distinguish local timeouts."""
	status, models = _OL._probe_models(timeout) if _OL is not None else ("unavailable", [])
	return ("unavailable" if status == "timeout" and not report_timeout else status), models


def _is_loopback_host(h):
	"""Return True for localhost and loopback literals (127.x, ::1)."""
	return _OL._is_loopback_host(h)


def resolve_url(url, ipv4_only=False):
	"""Return (URL with its host NAME replaced by an address, original Host header value or None); see provider_ollama."""
	return _OL._resolve_url(url, ipv4_only)


def _ipv4_url(url, ipv4_only=False):
	"""Return only the URL of resolve_url(url, ipv4_only): the host name replaced by its address (see there)."""
	return resolve_url(url, ipv4_only)[0]


def ollama_ipv4_only(config=None):
	"""Return True when the configuration says "helper_llm": {"ipv4_only": true} (resolve Ollama host names over AF_INET only)."""
	return _OL._ipv4_only(config)


def _probe_ollama_url(url, timeout):
	"""Ask one Ollama server for /api/tags; return (status, models) like probe_ollama_models() (see provider_ollama)."""
	return _OL._probe_url(url, timeout)


def opencode_selected_model():
	"""Only read recent model metadata, never attribute another project's sessions or tokens (see provider_opencode.selected_model)."""
	return provider("opencode").selected_model()


def detect_provider_available(provider, *, bins=None, dirs=None):
	"""Check local availability of PROVIDER, optionally using only one host's bins and dirs."""
	meta = PROVIDER_METADATA.get(provider)
	if not meta:
		return False
	for b in meta["bins"] if bins is None else bins:
		if PC.find_program(b, meta.get("bin_dirs") or ("$PATH",)):
			return True
	for d in meta["dirs"] if dirs is None else dirs:
		path = os.path.expanduser(os.path.expandvars(d))
		if os.path.isabs(path) and os.path.isdir(path):
			return True
	return False


def child_env(project=None, state=None, pid=None, base=None):
	"""Return the environment (a copy of BASE, default os.environ) for a child kit process: the neutral names SESSION_MASTER_PROJECT_DIR /
	SESSION_MASTER_DIR / SESSION_MASTER_PID plus the same value under the names of the DEFAULT_PROVIDER, for each of PROJECT, STATE, PID that is not None."""
	env = dict(os.environ if base is None else base)
	prov = provider(DEFAULT_PROVIDER)
	for value, neutral, attr in ((project, "SESSION_MASTER_PROJECT_DIR", "PROJECT_DIR_ENVS"), (state, "SESSION_MASTER_DIR", "MASTER_DIR_ENVS"),
	                             (pid, "SESSION_MASTER_PID", "PID_ENVS")):
		if value is not None:
			for k in (neutral,) + tuple(getattr(prov, attr, ())):
				env[k] = str(value)
	return env


SERVICE_ENV_DROP = ("SESSION_MASTER_PID", "SESSION_MASTER_SESSION_ID", "SESSION_MASTER_FENCE_TOKEN",	# per-session names of the kit itself
                    "SESSION_MASTER_PROJECT_ID")	# a service serves the whole registry, not the project of one agent


def service_env(base=None):
	"""Return a copy of BASE (default os.environ) for a long-running service of the master (dashboard, index watcher, keep-awake).

	A service outlives the session that starts it, so the session variables of every registered provider (session and thread ids,
	session process ids, messaging sockets and tokens) and the kit's own per-session names are left out. Project and state folders,
	API keys and the service owner (SESSION_MASTER_SERVICE_OWNER) stay."""
	env = {k: v for k, v in (os.environ if base is None else base).items() if k not in SERVICE_ENV_DROP}
	for prov in providers():
		strip = getattr(prov, "service_environment", None)
		env = strip(env) if strip else env
	return env


def env_session_pid():
	"""Return the session process id given by SESSION_MASTER_PID (or a provider-specific variable) as an int, or None."""
	for k in ("SESSION_MASTER_PID",) + tuple(k for p in providers() for k in p.PID_ENVS):
		v = os.environ.get(k, "")
		if v.isdigit():
			return int(v)
	return None


def env_provider_hint():
	"""Return the provider id implied by the environment (SESSION_MASTER_PROVIDER first, then provider-specific session variables), or None."""
	p = (os.environ.get("SESSION_MASTER_PROVIDER") or "").strip().lower()
	if p in PROVIDERS:
		return p
	for prov in providers():
		if any(os.environ.get(k) for k in prov.SESSION_ENVS):
			return prov.NAME
	return None


def session_title(pid, provider=None):
	"""Return the title the host application shows for the session with process PID (PROVIDER, default DEFAULT_PROVIDER), or "".

	Only providers whose host keeps a readable session file answer (see Provider.session_title)."""
	prov = _provider_obj(provider or DEFAULT_PROVIDER)
	if prov is None or not pid:
		return ""
	return prov.session_title(pid)


def session_activity(pid, provider=None):
	"""Return "busy" or "idle" for the session with process PID (PROVIDER, default DEFAULT_PROVIDER), or None when its host tells nothing."""
	prov = _provider_obj(provider or DEFAULT_PROVIDER)
	if prov is None or not pid:
		return None
	return prov.session_activity(pid)


def env_session_ids(pid, provider=None):
	"""Return session metadata dict (provider, session_id, socket) from environment."""
	out = {}
	if provider:
		out["provider"] = provider
	sid = os.environ.get("SESSION_MASTER_SESSION_ID") or ""
	own = _provider_obj(provider) if provider else None
	for k in tuple(k for p in ([own] if own else providers()) for k in p.SESSION_ID_ENVS):	# a known provider reads only its own variables
		sid = sid or os.environ.get(k) or ""
	if sid:
		out["session_id"] = sid
	for p in providers():
		p.session_env_extra(out, pid)
	return out


def env_fork_ids(provider):
	"""Return (session id, thread id) the host of PROVIDER sets for a forked session, or (None, None) (see Provider.fork_ids)."""
	prov = _provider_obj(provider)
	return prov.fork_ids() if prov else (None, None)


# ---- Process & Session Detection ----

def _cmd_tokens(cmd, win=None):
	"""Split the command line CMD into tokens (quote-aware on Windows, whitespace split elsewhere)."""
	return PC.cmd_tokens(cmd, win=win)


def _exe_name(cmd, win=None):
	"""Return the executable base name of CMD (lower-cased and without `.exe` on Windows), or ''."""
	return PC.exe_name(cmd, win=win)


def _script_arg(toks):
	"""Return what the interpreter in TOKS runs: the first argument that is not an option, or the module after `-m`; '' when there is none."""
	i = 1
	while i < len(toks):
		t = toks[i]
		if t == "-m" and i + 1 < len(toks):
			return toks[i + 1]
		if not t.startswith("-"):
			return t
		i += 1
	return ""


def _script_stem(script):
	"""Return the file name of SCRIPT without folder and extension (`/x/agy.py` -> `agy`)."""
	name = PC.posix_path(script).split("/")[-1]
	return name.rsplit(".", 1)[0] if "." in name else name


def detect_provider_cmd(cmd, win=None):
	"""Identify which AI coding agent CLI/hub owns CMD -> provider id (an entry of PROVIDERS) or None.

	An interpreter (node, bun, python) counts only when the script it RUNS (its first non-option argument, or the module
	after `-m`) names the agent; later arguments and other path components do not match.
	"""
	if not cmd:
		return None
	n = PC.exe_base(_exe_name(cmd, win=win))	# plain name: lower case, no .exe/.cmd/.bat (providers compare plain names only)
	toks = _cmd_tokens(cmd, win=win)
	script = _script_arg(toks)
	tail = [PC.posix_path(script)] if script else []	# providers match "/" only
	stem = _script_stem(script).lower() if script else ""

	for prov in providers():
		if prov.detect_cmd(n, tail, stem):
			return prov.NAME
	return None


def is_agent_session_cmd(cmd, win=None):
	"""True when CMD is the command line of a supported coding-agent session (see detect_provider_cmd)."""
	return detect_provider_cmd(cmd, win=win) is not None


def process_matches(name, cmd):
	"""True when the process command line CMD is a session of the provider NAME (Provider.matches_process); False when unknown."""
	prov = get_provider(name)
	return bool(prov is not None and prov.matches_process(cmd))


def is_claude_cmd(cmd):
	"""Old name: process_matches("claude", CMD) (the claude CLI, or node/bun running a claude-code script)."""
	return process_matches("claude", cmd)


def cmd_mentions_repo(cmd, repo):
	"""True when CMD explicitly targets REPO (e.g. Antigravity's --add-dir=<repo> or workspace path)."""
	if not cmd or not repo:
		return False
	return PC.names_path(cmd, repo)


def rule_complexity(pid, rule=None):
	"""Return the task complexity of the saved RULE of a provider, or the provider's default when the rule has no "complexity" key."""
	if isinstance(rule, dict) and "complexity" in rule:
		return str(rule["complexity"] or "")
	prov = provider(pid)
	return str(prov.DEFAULT_RULE.get("complexity") or "") if prov else ""
