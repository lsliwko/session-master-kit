#!/usr/bin/env python3
"""Multi-provider adapter layer for session-master-kit: the provider registry (package `providers`).

This package holds every provider file: base.py (the Provider interface), one <id>.py per provider, and this registry. Kit
modules import it as `providers` or load this file by path (providers/__init__.py); provider files are loaded by path too.

Supports: Claude Code, Gemini / Antigravity, GPT / Codex, Cursor, Windsurf / Cascade,
Cline / Roo Code, OpenCode, Aider, GitHub Copilot CLI, Kiro / Amazon Q, and Ollama / local OpenAI-compatible.

Python 3.8+ standard library only. Keeps Claude Code 100% backward compatible while enabling:
  - Process, CLI, and environment detection across all 11 coding-agent providers
  - Hook wire-protocol auto-detection, tool-call normalization, and native response formatting
  - Transcript discovery and parsing (Claude JSONL, Antigravity `transcript.jsonl`, Gemini CLI JSON, Codex/GPT JSONL)
  - Provider-aware model tiering (`top`, `mid`, `light`, `deep`) and neutral environment variable aliases
"""
import calendar
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platform_compat.py"), shared=True)


# ---- 10.8.1: Windows-safe atomic file operations. On Windows os.replace()/os.unlink() fail with PermissionError (WinError 5/32)
# while any other process has the target open (Python opens files without FILE_SHARE_DELETE), and open() fails the same way while
# a replace onto that file is in progress. Every kit writer/reader of shared state uses these helpers: they retry PermissionError
# with a short jittered backoff for up to RETRY_SECONDS and then raise the last error. POSIX never hits the retry path.
RETRY_SECONDS = 2.0


def _retry_sleep(attempt):
	"""Return the jittered backoff in seconds before retry number `attempt` (exponential, at most 0.1 s)."""
	import random
	return min(0.1, 0.005 * (2 ** min(int(attempt), 8))) * (0.5 + random.random() / 2)


def replace_retry(tmp, dst, seconds=None):
	"""os.replace(TMP, DST) through PC.replace_atomic: a Windows sharing violation is retried with backoff, elsewhere a
	PermissionError is raised at once. SECONDS is kept for older callers; the retry count is the one of replace_atomic."""
	PC.replace_atomic(tmp, dst)


def unlink_retry(path, seconds=None, missing_ok=True):
	"""os.unlink(PATH), retried on PermissionError; a missing file is fine when MISSING_OK. -> True when the file was removed."""
	deadline = time.time() + (RETRY_SECONDS if seconds is None else seconds)
	n = 0
	while True:
		try:
			os.unlink(path)
			return True
		except FileNotFoundError:
			if missing_ok:
				return False
			raise
		except PermissionError:
			if time.time() >= deadline:
				raise
			time.sleep(_retry_sleep(n))
			n += 1


def open_retry(path, mode="r", seconds=None, **kw):
	"""open(PATH, MODE, **KW), retried on PermissionError (a concurrent replace onto PATH on Windows). FileNotFoundError is raised at once."""
	deadline = time.time() + (RETRY_SECONDS if seconds is None else seconds)
	if "b" not in mode:
		kw.setdefault("encoding", "utf-8")
	n = 0
	while True:
		try:
			return open(path, mode, **kw)
		except PermissionError:
			if time.time() >= deadline:
				raise
			time.sleep(_retry_sleep(n))
			n += 1


def sqlite_ro_uri(path):
	"""10.8.1: read-only SQLite URI for PATH with the path percent-encoded ('?', '#', '%' and Windows drive paths are safe)."""
	import pathlib
	return pathlib.Path(os.path.abspath(path)).as_uri() + "?mode=ro"


def write_atomic(path, data, fsync=True):
	"""Write DATA (str or bytes) to a unique sibling temp file, fsync it, then replace_retry() it into PATH; the temp file is removed on error."""
	PC.state_files().write_file(path, data, fsync, replace_retry)

# ---- Provider registry: every provider-specific constant and function lives in providers/<name>.py ----
# Each provider file defines a subclass of Provider (providers/base.py: the whole interface, every member with a documented default)
# and ends with `PROVIDER = <Class>()`. This module is the registry: PROVIDERS is the ordered list of built-in provider ids (registering
# a provider = adding its id here), provider(name) returns the provider object (None for an unknown or plugin provider: the generic
# functions below then fall back to neutral defaults), and the tables below (PROVIDER_METADATA, DEFAULT_MODEL_TIERS, DEFAULT_PRICING,
# ...) are built from the providers. Callers use these functions and the provider objects' interface, never a provider id.
# This registry is providers/__init__.py, so `import providers` and the provider files share one folder.
PROVIDERS = (
	"claude",
	"gemini",
	"gpt",
	"cursor",
	"windsurf",
	"cline",
	"opencode",
	"aider",
	"copilot",
	"kiro",
	"ollama",
)
DEFAULT_PROVIDER = PROVIDERS[0]	# the provider assumed when nothing names one; its first hook protocol is the default wire format

_G = globals()
_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))	# the kit folder (this file is providers/__init__.py)
PROVIDER_DIR = os.path.join(_HERE, "providers")	# providers/base.py and one providers/<id>.py per provider


class _Self(object):
	"""Live view of this module's globals: what a provider sees as `self.P` (patches on the module stay visible)."""

	def __getattr__(self, name):
		"""Return the module-level name NAME."""
		try:
			return _G[name]
		except KeyError:
			raise AttributeError(name)


def _exec_file(mod_name, path):
	"""Load the Python file PATH as a new module named MOD_NAME and return it."""
	import importlib.util
	spec = _KL.spec(mod_name, path)
	mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(mod)
	return mod


def _load_providers():
	"""Load providers/base.py and the providers/<id>.py of every id in PROVIDERS -> {id: provider object}.

	Provider files import the base as `from provider_base import Provider`; that module name points at this kit's providers/base.py
	while they load (a kit copy elsewhere in the same process keeps its own). A missing or broken file, or one whose PROVIDER is not a
	Provider with the registered id as NAME, is skipped.
	"""
	out = {}
	prev_bytecode = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	key = "smk_provider_base:" + _HERE
	prev_base = sys.modules.get("provider_base")
	try:
		try:
			base = sys.modules.get(key) or _exec_file(key, os.path.join(PROVIDER_DIR, "base.py"))
		except Exception:
			return out	# no base (a trimmed kit copy): no providers, the generic fallbacks answer
		sys.modules[key] = base
		sys.modules["provider_base"] = base
		view = _Self()
		for name in PROVIDERS:
			try:
				prov = _exec_file("smk_provider_" + name, os.path.join(PROVIDER_DIR, name + ".py")).PROVIDER
			except Exception:
				continue
			if isinstance(prov, base.Provider) and prov.NAME == name:
				prov.bind(view)
				out[name] = prov
	finally:
		if prev_base is None:
			sys.modules.pop("provider_base", None)
		else:
			sys.modules["provider_base"] = prev_base
		sys.dont_write_bytecode = prev_bytecode
	return out


PROVIDER_INSTANCES = _load_providers()


def provider(name):
	"""Return the provider object of the id NAME, or None for an unknown or plugin provider."""
	return PROVIDER_INSTANCES.get(name)


_provider_obj = provider	# for functions whose `provider` parameter (a provider id) hides provider()


def iter_providers(enabled=None):
	"""Yield the registered provider objects in registration (PROVIDERS) order; ENABLED (ids, e.g. the "enabled_providers" setting)
	keeps only those. The one way kit code walks the providers: a new providers/<id>.py + its id in PROVIDERS shows up everywhere."""
	keep = None if enabled is None else set(enabled)
	for name in PROVIDERS:
		prov = PROVIDER_INSTANCES.get(name)
		if prov is not None and (keep is None or name in keep):
			yield prov


def get_provider(name):
	"""Return the provider object of the id NAME (case and spaces ignored), or None for an unknown or plugin provider."""
	return PROVIDER_INSTANCES.get(str(name or "").strip().lower())


def providers():
	"""Return the loaded provider objects in PROVIDERS order (a list of iter_providers())."""
	return list(iter_providers())


def provider_ids(enabled=None):
	"""Return the ids of iter_providers(ENABLED) as a list (registration order)."""
	return [p.NAME for p in iter_providers(enabled)]


def canonical_provider(name):
	"""Return the provider id for NAME or one of its Provider.ALIASES (case and spaces ignored); an unknown NAME comes back lower-cased."""
	key = str(name or "").strip().lower()
	if key in PROVIDER_INSTANCES:
		return key
	for prov in iter_providers():
		if key in prov.ALIASES:
			return prov.NAME
	return key


def review_models():
	"""Return the model ids hosts record for automatic reviews (Provider.REVIEW_MODELS of every provider)."""
	return frozenset(_merged("REVIEW_MODELS"))


def synthetic_models():
	"""Return the model ids hosts record for turns that are no model request (Provider.SYNTHETIC_MODELS of every provider)."""
	return frozenset(_merged("SYNTHETIC_MODELS"))


def _merged(attr):
	"""Return the members of the tuple attribute ATTR of every provider, in registration order, without repeats."""
	return list(dict.fromkeys(x for p in iter_providers() for x in getattr(p, attr)))


def project_dirs():
	"""Return the project folders the registered hosts keep (Provider.PROJECT_DIRS), in registration order."""
	return _merged("PROJECT_DIRS")


def instruction_files():
	"""Return the project files the registered hosts load into every session (Provider.INSTRUCTION_FILES)."""
	return _merged("INSTRUCTION_FILES")


def memory_indexes(project_dir):
	"""Return the host memory index files of PROJECT_DIR (Provider.memory_index; hosts without one are skipped)."""
	return [m for m in (p.memory_index(project_dir) for p in iter_providers()) if m]


def _metadata(prov):
	"""Return the PROVIDER_METADATA entry of one provider."""
	meta = {"label": prov.LABEL or prov.NAME, "hooks_file": prov.HOOKS_FILE, "bins": tuple(prov.BINS), "bin_dirs": tuple(prov.BIN_DIRS), "dirs": tuple(prov.DIRS),
	        "envs": tuple(prov.ENVS)}
	if prov.SUBAGENT_CLI:
		meta["subagent_cli"] = prov.SUBAGENT_CLI
	return meta


PROVIDER_METADATA = {p.NAME: _metadata(p) for p in providers()}

LOCAL_PROVIDERS = tuple(p.NAME for p in providers() if p.LOCAL)


def local_models(name, timeout=None):
	"""Return (status, models) of the local model server of the provider NAME ("unavailable" for a provider without one).

	TIMEOUT None means the provider's default probe timeout.
	"""
	prov = provider(name)
	return prov.local_models(timeout=timeout) if prov else ("unavailable", [])


def model_installed(name, model, installed):
	"""Return True when the model id MODEL is one of the INSTALLED names, compared the way the provider NAME compares them."""
	prov = provider(name)
	return prov.model_installed(model, installed) if prov else str(model) in [str(m) for m in installed or ()]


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


def probe_ollama_models(timeout=0.5):
	"""Return (status, models): available, empty, or unavailable for the local Ollama metadata endpoint."""
	return _OL._probe_models(timeout) if _OL is not None else ("unavailable", [])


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


DEFAULT_MODEL_TIERS = {p.NAME: dict(p.TIERS) for p in providers() if p.TIERS}

# Approximate USD per 1M tokens (input, cache_read, cache_creation, output). Override via config "pricing".
DEFAULT_PRICING = {k: v for p in providers() for k, v in p.PRICING.items()}

# Canonical tool-name mapping across providers -> Claude-style canonical names used by hooks & activity rules
_TOOL_ALIASES = {k: v for p in providers() for k, v in p.TOOL_ALIASES.items()}
_COMMAND_TOOLS = tuple(t for p in providers() for t in p.COMMAND_TOOLS)	# hook tool names whose arguments hold the shell command
_FILE_TOOLS = tuple(t for p in providers() for t in p.FILE_TOOLS)	# hook tool names whose arguments hold a file path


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

DEFAULT_EXEMPT_AGENT_TYPES = tuple(t for p in providers() for t in p.EXEMPT_AGENT_TYPES)


# ---- Environment helpers (neutral aliases + full Claude backward compatibility) ----

def env_project_dir():
	"""Return the absolute project folder named by SESSION_MASTER_PROJECT_DIR (or the provider-specific variable), or None."""
	for k in ("SESSION_MASTER_PROJECT_DIR",) + tuple(k for p in providers() for k in p.PROJECT_DIR_ENVS):
		v = os.environ.get(k)
		if v:
			return os.path.abspath(v)
	return None


def is_home_or_parent(path):
	"""Return whether PATH resolves to the current user's home or one of its ancestors."""
	home = os.path.expanduser("~")
	if not os.path.isabs(home):
		return False
	home = os.path.realpath(home)
	path = os.path.realpath(path)
	if os.path.normcase(os.path.join(home, "")).startswith(os.path.normcase(os.path.join(path, ""))):
		return True
	while True:  # realpath can preserve alternate spellings on case-insensitive file systems
		try:
			if os.path.samefile(path, home):
				return True
		except OSError:
			pass
		parent = os.path.dirname(home)
		if parent == home:
			return False
		home = parent


def find_project():
	"""Use the configured project, nearest project marker, or the current directory."""
	configured = env_project_dir()
	if configured:
		return configured
	start = folder = os.getcwd()
	markers = project_dirs()
	while True:
		if os.path.exists(os.path.join(folder, ".git")):  # worktrees have a .git file
			return folder
		if any(os.path.isdir(os.path.join(folder, marker)) for marker in markers) and not is_home_or_parent(folder):
			return folder
		parent = os.path.dirname(folder)
		if parent == folder:
			return start
		folder = parent


def env_state_dir():
	"""Return the absolute state folder named by SESSION_MASTER_DIR (or the provider-specific variable), or None."""
	for k in ("SESSION_MASTER_DIR",) + tuple(k for p in providers() for k in p.MASTER_DIR_ENVS):
		v = os.environ.get(k)
		if v:
			return os.path.abspath(os.path.expanduser(v))
	return None


def env_rag_dir():
	"""Return the search index folder named by SESSION_MASTER_RAG_DIR (or the provider-specific variable, e.g. an older alias), or None."""
	for k in ("SESSION_MASTER_RAG_DIR",) + tuple(k for p in providers() for k in p.RAG_DIR_ENVS):
		v = os.environ.get(k)
		if v:
			return v
	return None


def project_dir(kit_dir):
	"""Return the project containing an installed kit, or discover it from the environment and cwd."""
	if os.path.basename(kit_dir) == "session-master-kit":
		return os.path.dirname(kit_dir)
	return find_project()


OWNER_FILE = "project.json"	# in a state folder: {"path": project folder that owns it, "mount": true when that is the root of a disk}
MACHINE_FOLDER = "machine"	# in state_root(): the files that the masters of all projects share (machine_runs.py)


def _project_registry_module(kit_dir=None):
	"""Load the project registry and its display-name rules."""
	kit = kit_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	return _KL.load("smk_project_registry", os.path.join(kit, "project_registry.py"), shared=True)


def configured_project_name(config):
	"""Return the optional name of the coordination home."""
	return _project_registry_module().configured_project_name(config) if "project_name" in config else None


def home_project_name(project, config):
	"""Display name of the coordination home."""
	return configured_project_name(config) or os.path.basename(project)


def project_registry(kit_dir, config=None, state=None):
	"""Load the optional registry from the coordination home only."""
	home = project_dir(kit_dir)
	if config is None:
		config = load_config(home, kit_dir)
	if not config.get("projects"):
		return None
	return _project_registry_module(kit_dir).Registry(home, state or state_dir(home, config), config, env_rag_dir())


def project_id(project):
	"""Return the identifier of PROJECT: <folder name, safe characters only>-<8 hex digits of the SHA-256 of its normalised real path>."""
	key = PC.path_key(os.path.realpath(project))
	name = re.sub(r"[^A-Za-z0-9._-]+", "-", key.rstrip("/").rsplit("/", 1)[-1]).strip(".-")[:24] or "project"
	return "%s-%s" % (name, hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:8])


def temp_folder(project, purpose):
	"""Create a folder for PURPOSE (lower-case letters) in the system temp folder and return its path: smk-<project_id>-<purpose>-XXXXXXXX.
	The maintenance removes a forgotten one, and only for the project named in it."""
	return tempfile.mkdtemp(prefix="smk-%s-%s-" % (project_id(project), purpose))


def state_root():
	"""Return the folder of the default state folders: $SESSION_MASTER_STATE_ROOT, else ~/.cache/claude-master."""
	return os.path.abspath(os.path.expanduser(os.environ.get("SESSION_MASTER_STATE_ROOT") or "~/.cache/claude-master"))


def state_owner(folder):
	"""Return the project path in the owner file of the state folder FOLDER, or None without a readable one."""
	try:
		with open(os.path.join(folder, OWNER_FILE), encoding="utf-8") as f:
			path = json.load(f)["path"]
		return path if isinstance(path, str) and path else None
	except (OSError, ValueError, KeyError, TypeError, RecursionError):
		return None


def _same_project(a, b):
	"""True when the folders A and B are one project folder."""
	return PC.path_key(os.path.realpath(a)) == PC.path_key(os.path.realpath(b))


def _project_gone(path):
	"""True when nothing exists at PATH; False when it exists, cannot be checked, or its drive is not connected."""
	try:
		os.lstat(path)
	except (FileNotFoundError, NotADirectoryError):
		drive = os.path.splitdrive(path)[0]
		return not drive or os.path.exists(drive + os.sep)
	except (OSError, ValueError):
		pass
	return False


def _lock_pid(folder):
	"""Return the process id of the master session in the state folder FOLDER when that process runs, else None."""
	try:
		with open(os.path.join(folder, "master.json"), encoding="utf-8") as f:
			pid = json.load(f).get("pid")
		return pid if type(pid) is int and PC.pid_running(pid) else None
	except (OSError, ValueError, AttributeError, OverflowError):
		return None


def state_dir(project, config=None):
	"""Return the state folder of PROJECT: the environment override, else config "state_dir" (relative to the project), else a folder below
	state_root(): <project folder name>, or <project_id> when that one belongs to another project of the same name (or is MACHINE_FOLDER). Writes nothing."""
	env = env_state_dir()
	if env:
		return env
	cfg_dir = (config or {}).get("state_dir")
	if cfg_dir:
		return os.path.normpath(os.path.join(project, os.path.expanduser(str(cfg_dir))))
	base = os.path.join(state_root(), os.path.basename(PC.strip_trailing_sep(os.path.abspath(project))))
	if os.path.basename(base).lower() == MACHINE_FOLDER:
		return os.path.join(state_root(), project_id(project))
	owner = state_owner(base)
	if owner and _same_project(owner, project):
		return base
	own = os.path.join(state_root(), project_id(project))
	if os.path.exists(os.path.join(own, OWNER_FILE)):	# claimed before: the answer stays the same when BASE becomes free
		return own
	if owner and (not _project_gone(owner) or _lock_pid(base)):
		return own
	return base	# not owned yet, or the project of this state folder was moved


def _running_owner(folder, project):
	"""Return the other project folder of the same name in which the master session of the state folder FOLDER (without an owner file) works,
	or None when there is none or the system does not tell (Windows)."""
	pid = _lock_pid(folder)
	path = os.path.realpath((PC.proc_cwd(pid) if pid else None) or project)
	while path != os.path.dirname(path) and not _same_project(path, project):
		if os.path.basename(path) == os.path.basename(folder) and os.path.isdir(os.path.join(path, "session-master-kit")):
			return path
		path = os.path.dirname(path)
	return None


def _claim_folder(project, folder):
	"""Make PROJECT the owner of the state folder FOLDER when it has no owner or its project is gone. Return the path of the existing project
	that owns it, else None."""
	owner = state_owner(folder)
	if owner and _same_project(owner, project):
		return None
	sf = PC.state_files()
	with sf.locked(os.path.join(folder, "master.json"), sf.COMMAND_WAIT, ".flock"):	# the guard of the master lock: one claim at a time
		owner = state_owner(folder)
		if owner and (_same_project(owner, project) or not _project_gone(owner)):
			return None if _same_project(owner, project) else owner
		other = None if owner else _running_owner(folder, project)
		path = os.path.realpath(other or project)
		write_atomic(os.path.join(folder, OWNER_FILE), json.dumps({"path": path, "mount": True} if os.path.ismount(path) else {"path": path}))
		return other


def claim_state_dir(project, config=None, folder=None):
	"""Record PROJECT as the owner of its state folder (FOLDER = the one this process uses, default state_dir()). Return (state folder, other): OTHER is the existing project that owns a state folder
	set by the environment or the configuration, else None. A default folder that belongs to another project is never returned."""
	folder = folder or state_dir(project, config)
	other = _claim_folder(project, folder)
	if other and not env_state_dir() and not (config or {}).get("state_dir"):	# another project was first: the next answer is <project_id>
		folder = state_dir(project, config)
		other = _claim_folder(project, folder)
	return folder, other


def main_checkout(project):
	"""Main checkout of the git worktree PROJECT (`.git` file "gitdir: MAIN/.git/worktrees/NAME"), or None when PROJECT is no worktree."""
	try:
		with open(os.path.join(project, ".git"), encoding="utf-8") as f:
			line = f.read().strip()
	except (OSError, ValueError):
		return None
	parts = PC.posix_path(os.path.normpath(os.path.join(project, line[7:].strip()))).split("/.git/worktrees/")
	return os.path.normpath(parts[0]) if line.startswith("gitdir:") and len(parts) == 2 else None


def shared_state_warning(project, folder, other):
	"""Return the warning line for the state folder FOLDER that PROJECT uses although it belongs to the project OTHER."""
	return ("WARNING: the state folder %s belongs to the project %s; %s uses it too, so both share one master lock, inbox and process list. "
	        "Give each project its own \"state_dir\" (configuration) or SESSION_MASTER_DIR." % (folder, other, os.path.realpath(project)))


def safe_int(value, default):
	"""Return int(VALUE), or DEFAULT when VALUE is missing, `true` or not a number (configuration and environment values must never crash a hook)."""
	try:
		return int(value) if value not in (None, "") and value is not True else default
	except (TypeError, ValueError):
		try:
			return int(float(value))
		except (TypeError, ValueError, OverflowError):
			return default


def safe_float(value, default):
	"""Return float(VALUE), or DEFAULT when VALUE is missing or not a number."""
	try:
		return float(value) if value not in (None, "") else default
	except (TypeError, ValueError):
		return default


def path_inside(path, folder):
	"""True when PATH is FOLDER itself or lies below it (compared on path boundaries, so `/work/proj-b` is not inside `/work/proj`)."""
	p = os.path.normcase(os.path.abspath(path))
	f = os.path.normcase(os.path.abspath(folder))
	return PC.path_under(p, f)


# ---- 10.9.0: JSON5 configuration files (comments, trailing commas, unquoted keys, single-quoted strings) ----

CONFIG_NAMES = ("session-master-config.json", "session-master.json", "session-master.example.json")


class Json5Error(ValueError):
	"""Raised by json5_loads() for a document that is not valid JSON5."""


class _Json5Parser(object):
	"""Recursive-descent parser for the JSON5 subset used by configuration files (standard library only)."""

	_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
	_NUM = re.compile(r"[+-]?(?:0[xX][0-9a-fA-F]+|Infinity|NaN|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
	_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")

	def __init__(self, text):
		"""Store the text to parse; a leading byte-order mark is ignored."""
		self.s = text[1:] if text.startswith("﻿") else text
		self.i = 0

	def fail(self, msg):
		"""Raise Json5Error with msg and the line/column of the current position."""
		line = self.s.count("\n", 0, self.i) + 1
		col = self.i - (self.s.rfind("\n", 0, self.i) + 1) + 1
		raise Json5Error("%s at line %d column %d" % (msg, line, col))

	def ws(self):
		"""Skip whitespace, // line comments and /* block comments */."""
		s, n = self.s, len(self.s)
		while self.i < n:
			c = s[self.i]
			if c in " \t\r\n﻿ ":
				self.i += 1
			elif s.startswith("//", self.i):
				j = s.find("\n", self.i)
				self.i = n if j < 0 else j + 1
			elif s.startswith("/*", self.i):
				j = s.find("*/", self.i + 2)
				if j < 0:
					self.fail("unterminated comment")
				self.i = j + 2
			else:
				break

	def parse(self):
		"""Return the single top-level value; trailing content other than whitespace/comments is an error."""
		self.ws()
		v = self.value()
		self.ws()
		if self.i != len(self.s):
			self.fail("unexpected content after the value")
		return v

	def value(self):
		"""Parse an object, array, string, number or literal at the current position."""
		if self.i >= len(self.s):
			self.fail("unexpected end of input")
		c = self.s[self.i]
		if c == "{":
			return self.obj()
		if c == "[":
			return self.arr()
		if c in "\"'":
			return self.string()
		for lit, val in (("true", True), ("false", False), ("null", None)):
			if self.s.startswith(lit, self.i) and not self._ident_char(self.i + len(lit)):
				self.i += len(lit)
				return val
		m = self._NUM.match(self.s, self.i)
		if m:
			self.i = m.end()
			t = m.group(0)
			sign = -1 if t.startswith("-") else 1
			body = t.lstrip("+-")
			if body.lower().startswith("0x"):
				return sign * int(body, 16)
			if body == "Infinity":
				return sign * float("inf")
			if body == "NaN":
				return float("nan")
			return sign * (float(body) if any(ch in body for ch in ".eE") else int(body))
		self.fail("unexpected character %r" % c)

	def _ident_char(self, j):
		"""Return True when the character at index j continues an identifier."""
		return j < len(self.s) and (self.s[j].isalnum() or self.s[j] in "_$")

	def string(self):
		"""Parse a single- or double-quoted string with JSON5 escapes (including line continuations)."""
		q = self.s[self.i]
		self.i += 1
		out = []
		s, n = self.s, len(self.s)
		while True:
			if self.i >= n:
				self.fail("unterminated string")
			c = s[self.i]
			if c == q:
				self.i += 1
				return "".join(out)
			if c == "\n":
				self.fail("line break inside a string")
			if c != "\\":
				out.append(c)
				self.i += 1
				continue
			self.i += 1
			if self.i >= n:
				self.fail("unterminated string")
			e = s[self.i]
			self.i += 1
			if e in self._ESC:
				out.append(self._ESC[e])
			elif e == "\n":
				pass
			elif e == "\r":
				if s.startswith("\n", self.i):
					self.i += 1
			elif e in "xu":
				k = 2 if e == "x" else 4
				h = s[self.i:self.i + k]
				if len(h) != k or any(ch not in "0123456789abcdefABCDEF" for ch in h):
					self.fail("bad \\%s escape" % e)
				out.append(chr(int(h, 16)))
				self.i += k
			else:
				out.append(e)

	def key(self):
		"""Parse an object key: a quoted string or an unquoted identifier."""
		if self.s[self.i] in "\"'":
			return self.string()
		m = self._IDENT.match(self.s, self.i)
		if not m:
			self.fail("expected a key")
		self.i = m.end()
		return m.group(0)

	def obj(self):
		"""Parse an object; a trailing comma before the closing brace is accepted."""
		self.i += 1
		d = {}
		while True:
			self.ws()
			if self.i >= len(self.s):
				self.fail("unterminated object")
			if self.s[self.i] == "}":
				self.i += 1
				return d
			k = self.key()
			self.ws()
			if self.s[self.i:self.i + 1] != ":":
				self.fail("expected ':'")
			self.i += 1
			self.ws()
			d[k] = self.value()
			self.ws()
			c = self.s[self.i:self.i + 1]
			if c == ",":
				self.i += 1
			elif c != "}":
				self.fail("expected ',' or '}'")

	def arr(self):
		"""Parse an array; a trailing comma before the closing bracket is accepted."""
		self.i += 1
		a = []
		while True:
			self.ws()
			if self.i >= len(self.s):
				self.fail("unterminated array")
			if self.s[self.i] == "]":
				self.i += 1
				return a
			a.append(self.value())
			self.ws()
			c = self.s[self.i:self.i + 1]
			if c == ",":
				self.i += 1
			elif c != "]":
				self.fail("expected ',' or ']'")


def json5_loads(text):
	"""Return the Python value of a JSON5 document (a JSON document is parsed by json.loads first); raise Json5Error when invalid."""
	try:
		return json.loads(text)
	except ValueError:
		return _Json5Parser(text).parse()


def json5_load(path):
	"""Return the Python value of the JSON5 file at path (UTF-8, with or without BOM)."""
	with open(path, encoding="utf-8-sig") as f:
		return json5_loads(f.read())


def config_file(directory):
	"""Return the first existing configuration file of directory in CONFIG_NAMES order (new name first), or None."""
	for name in CONFIG_NAMES:
		p = os.path.join(directory, name)
		if os.path.isfile(p):
			return p
	return None


def default_project_dir():
	"""Return the project folder name of the DEFAULT_PROVIDER host (its first Provider.PROJECT_DIRS entry), or "" when it has none."""
	prov = provider(DEFAULT_PROVIDER)
	return prov.PROJECT_DIRS[0] if prov is not None and prov.PROJECT_DIRS else ""


def config_paths(project, kit_dir=None):
	"""Return the configuration files that exist, in load order: <project>/<default host folder>/ (older location), then the kit folder installed
	in the project. KIT_DIR (the running kit) counts only when that folder has no configuration file."""
	own = config_file(os.path.join(project, "session-master-kit")) or (config_file(kit_dir) if kit_dir else None)
	return [p for p in (config_file(os.path.join(project, default_project_dir())), own) if p]


_CONFIG_WARNED = set()


def load_config(project, kit_dir=None):
	"""Return the merged configuration dict (keys of the kit folder's file replace those of .claude/); unreadable files are skipped."""
	cfg = {}
	for p in config_paths(project, kit_dir):
		try:
			d = json5_load(p)
		except Exception as e:
			if p not in _CONFIG_WARNED:  # a file with a syntax error means defaults; say so once per process
				_CONFIG_WARNED.add(p)
				sys.stderr.write("session-master: configuration file %s is not readable (%s); defaults apply\n" % (p, str(e)[:120]))
			continue
		if isinstance(d, dict):
			cfg.update(d)
	return cfg


def _insert_project_name(text, settings, name):
	"""Insert the first field of a JSON5 object without reformatting existing text."""
	parser = _Json5Parser(text)
	parser.ws()
	parser.i += 1  # opening brace of the validated object
	start = parser.i + int(text.startswith("\ufeff"))
	space = re.match(r"[ \t\r\n]*", text[start:])[0]
	newline = re.search(r"(\r?\n)([ \t]*)$", space)
	prefix = newline[0] if newline else space
	colon, comma = ": ", ""
	if settings:
		parser.ws()
		parser.key()
		offset = parser.i + int(text.startswith("\ufeff"))
		colon = re.match(r"[ \t]*:[ \t]*", text[offset:])
		colon, comma = (colon[0] if colon else ": "), ","
	elif newline:
		prefix += "\t" if "\t" in prefix else "  "
	return text[:start] + prefix + '"project_name"' + colon + json.dumps(name, ensure_ascii=False) + comma + text[start:]


def store_project_name(project, kit_dir):
	"""Try to name the project under the claim guard. Return the name and path only after writing."""
	try:
		if os.path.isfile(os.path.join(project, "tests", "run-packs.py")) and config_file(project):
			return None  # source checkout, including the fixtures that copy it
		paths = config_paths(project, kit_dir)
		local = os.path.join(project, "session-master-kit")
		path = next((p for p in reversed(paths) if path_inside(os.path.realpath(p), os.path.realpath(project))), None)
		if not path:
			if paths or not os.path.isdir(local):
				return None
			path = os.path.join(local, CONFIG_NAMES[0])
		if os.path.islink(path) or not path_inside(os.path.realpath(path), os.path.realpath(project)):
			return None
		name = _project_registry_module().guess_project_name(project)
		if not name:
			return None
		text, settings, mode = "{}\n", {}, 0
		for candidate in paths:
			with open(candidate, encoding="utf-8", newline="") as stream:
				raw = stream.read()
			values = json5_loads(raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n"))
			if not isinstance(values, dict) or "project_name" in values:
				return None
			if candidate == path:
				text, settings = raw, values
				mode = PC.mode_bits(os.stat(candidate))
				if (mode and not mode & 0o222) or not os.access(candidate, os.W_OK):
					return None
		directory = os.path.dirname(path)
		directory_mode = PC.mode_bits(os.stat(directory))
		if (directory_mode and not directory_mode & 0o222) or not os.access(directory, os.W_OK):
			return None
		def replace(tmp, dest):
			"""Preserve the settings file's permission bits on the atomic replacement."""
			if path not in paths:
				if not PC.move_exclusive(tmp, dest):
					raise FileExistsError(dest)
				return
			with open(dest, encoding="utf-8", newline="") as stream:
				if stream.read() != text:
					raise OSError("settings changed during claim")
			PC.apply_mode(tmp, mode)
			replace_retry(tmp, dest)

		PC.state_files().write_file(path, _insert_project_name(text, settings, name), replace=replace)
		return name, path
	except Exception:
		return None  # a guess or a configuration write must never interrupt the claim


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


# ---- Model Tiering ----

def saved_settings(state, config):
	"""Use the same local dashboard overrides in CLI and context hooks."""
	base = config.get("general_settings") if isinstance(config, dict) else None
	settings = dict(base) if isinstance(base, dict) else {}
	try:
		with open(os.path.join(state, "general-settings.json"), encoding="utf-8") as f:
			data = json.load(f)
		if isinstance(data, dict):
			settings.update(data)
	except (OSError, ValueError):
		pass
	return settings


KNOWN_PROVIDER_MODELS = {p.NAME: list(p.KNOWN_MODELS) for p in providers() if p.KNOWN_MODELS}


def known_models(provider, config=None):
	"""Models known for PROVIDER without a live listing: config "provider_models"[PROVIDER] when it is a list, else the built-in KNOWN_PROVIDER_MODELS."""
	cfg = ((config or {}).get("provider_models") or {}).get(provider) if isinstance((config or {}).get("provider_models"), dict) else None
	if isinstance(cfg, list):
		return [str(m).strip() for m in cfg if str(m or "").strip()]
	return list(KNOWN_PROVIDER_MODELS.get(provider, []))


def parse_model_tier(value):
	"""Split a tier string into its model ID and normalized effort (empty means Auto)."""
	model, *rest = re.split(r",(?![^\[\]]*\])", value, maxsplit=1)
	effort = rest[0].strip().lower() if rest else ""
	return model.strip(), effort if effort != "auto" else ""


def validate_effort(pid, model, effort):
	"""Return a normalized CLI effort or raise with the levels available for the model."""
	effort = (effort or "").strip().lower()
	if effort in ("", "auto"):
		return ""
	prov = provider(pid)
	levels = prov.effort_levels(model) if prov else ()
	if effort not in levels:
		raise ValueError(f"Unknown effort {effort!r} for {pid} model {model!r}. Choose {', '.join(('Auto', *levels))}.")
	return effort


def _tier_entries(config, settings):
	"""Merge partial overrides tier by tier. Dashboard choices take precedence over project defaults."""
	tiers = {pid: {tier: parse_model_tier(value) for tier, value in mapping.items()}
	         for pid, mapping in DEFAULT_MODEL_TIERS.items()}
	for source in (config, settings):
		overrides = source.get("model_tiers") if isinstance(source, dict) else None
		for pid, mapping in (overrides.items() if isinstance(overrides, dict) else ()):
			if pid in tiers and isinstance(mapping, dict):
				for key, name in mapping.items():
					if key in tiers[pid] and isinstance(name, str):
						entry = parse_model_tier(name)
						if entry[0]:
							tiers[pid][key] = entry
	return tiers


def model_tiers(config=None, settings=None):
	"""Return only model IDs for the effective tiers."""
	return {pid: {tier: model for tier, (model, _) in tiers.items()}
	        for pid, tiers in _tier_entries(config, settings).items()}


_REPORTED_TIER_EFFORTS = set()


def model_tier_efforts(config=None, settings=None):
	"""Return validated efforts for the effective tiers, reporting invalid entries once per process."""
	result = {}
	for pid, tiers in _tier_entries(config, settings).items():
		result[pid] = {}
		for tier, (model, effort) in tiers.items():
			try:
				result[pid][tier] = validate_effort(pid, model, effort)
			except ValueError as exc:
				key = (pid, tier, model, effort)
				if key not in _REPORTED_TIER_EFFORTS:
					_REPORTED_TIER_EFFORTS.add(key)
					print(f"model_tiers.{pid}.{tier}: {exc} Using Auto.", file=sys.stderr)
				result[pid][tier] = ""
	return result


def tier_model_warnings(config, settings):
	"""Yield one warning per tier whose model is absent from the provider's offline list."""
	tiers = model_tiers(config, settings)
	for prov in iter_providers():
		offered = prov.offered_models()
		for tier, model in tiers.get(prov.NAME, {}).items():
			if offered and not prov.model_installed(model, offered):
				yield f"model_tiers.{prov.NAME}.{tier}: {model!r} is absent from the local model list"


FAMILY_WORDS = (("light", ("haiku", "nano", "lite", "mini", "small", "flash", "7b", "luna")), ("mid", ("sonnet",)))	# model-family words of the non-premium tiers
MODEL_FAMILIES = ("opus", "sonnet", "haiku")	# short model aliases that stand for one family (folded into the full model id)
MODEL_SUFFIX_RE = re.compile(r":(?:" + "|".join(MODEL_FAMILIES) + r"|claude-[\w.-]+)$")	# ":<model>" at the end of a sub-agent label


def family_tier(model):
	"""Return the tier ("deep", "top", "light" or "mid") that family words in the model id MODEL give, or "" when none matches.

	The one keyword decision shared by every tier function: Provider.PREMIUM_KEYWORDS (top, deep) first, then FAMILY_WORDS
	and GPT-6 families. A provider's model_tiers table still wins where a caller checks it before this fallback.
	"""
	name = str(model or "").lower()
	for prov in iter_providers():
		for word, tier in prov.PREMIUM_KEYWORDS:
			if word in name:
				return tier
	for tier, words in FAMILY_WORDS:
		if any(re.search(r"(?<!ge)" + w, name) for w in words):	# "gemini" is not "mini"
			return tier
	gpt6 = re.search(r"\bgpt-6(?:\.\d+)?-(astra|sol|terra)\b", name)
	if gpt6:
		return "top" if gpt6.group(1) == "astra" else "mid"
	return ""


def model_family(model):
	"""Return the MODEL_FAMILIES word (opus, sonnet, haiku) contained in the model id MODEL, or None."""
	name = str(model or "").lower()
	return next((f for f in MODEL_FAMILIES if f in name), None)


def resolve_model_tier(model, provider=None, config=None, settings=None):
	"""Use mid for normal agent work and pass explicit model names through."""
	prov = (provider or env_provider_hint() or DEFAULT_PROVIDER).lower()
	model = (model or "mid").strip() or "mid"
	return model_tiers(config, settings).get(prov, {}).get(model.lower(), model)


def tier_gaps(provider, config=None, settings=None, models=None):
	"""Return {tier: recommended model or ""} for the tiers of PROVIDER without a usable model.

	A tier is missing when the merged tier table (model_tiers) has no name for it, or when the model list (MODELS, default
	known_models) is not empty and no model in it equals the tier's name or contains it (case-insensitive, "_" read as "-",
	so the alias "opus" matches "claude-opus-5-5"). The recommendation is the first listed model whose family_tier is the
	tier ("" = none fits). No network call: only the configured or built-in list is used."""
	tiers = model_tiers(config, settings).get(provider) or {}
	names = list(models) if models is not None else known_models(provider, config)
	low = [str(m).lower().replace("_", "-") for m in names]
	gaps = {}
	for tier in ("top", "mid", "light", "deep"):
		name = str(tiers.get(tier) or "").lower().replace("_", "-")
		if name and (not low or any(name == m or name in m for m in low)):
			continue
		gaps[tier] = next((m for m in names if family_tier(m) == tier), "")
	return gaps


def premium_tier(model, provider, tiers):
	"""Check aliases and explicit expensive model IDs, including cross-provider requests."""
	name = model.lower().strip()
	for tier in ("top", "deep"):
		if name == tier:
			return tier
	if name in (tiers[provider]["mid"].lower(), tiers[provider]["light"].lower()):
		return None  # mid wins over top/deep on ties (e.g. kiro mid == top)
	for tier in ("top", "deep"):
		if name == tiers[provider][tier].lower():
			return tier
	own = {v.lower() for m in (tiers, DEFAULT_MODEL_TIERS) for v in m.get(provider, {}).values()}
	if name in own:
		return None
	for mappings in (tiers, DEFAULT_MODEL_TIERS):
		for values in mappings.values():
			for tier in ("top", "deep"):
				if name == values[tier].lower():
					return tier
	for prov in providers():
		for word, tier in prov.PREMIUM_KEYWORDS:
			if word in name:
				return tier
	return None


# ---- Hook wire-protocol adapter: each provider recognises, normalizes and answers its own hook payloads ----

def protocol_owner(protocol):
	"""Return the provider object that owns the hook wire format PROTOCOL, or None."""
	for prov in providers():
		if protocol in prov.PROTOCOLS:
			return prov
	return None


def _default_hook_provider():
	"""Return the provider of the default hook wire format (the one a payload without a recognised shape uses)."""
	return provider(DEFAULT_PROVIDER)


def default_protocol():
	"""Return the default hook wire format: the first protocol of DEFAULT_PROVIDER (its id when it has none or is not loaded)."""
	dprov = _default_hook_provider()
	return dprov.PROTOCOLS[0] if dprov is not None and dprov.PROTOCOLS else DEFAULT_PROVIDER


def protocol_has(protocol, feature):
	"""True when the hook wire format PROTOCOL has FEATURE ("agent_model_hints", "precompact", "queued_nudges"; Provider.PROTOCOL_FEATURES)."""
	owner = protocol_owner(protocol)
	return bool(owner) and feature in owner.PROTOCOL_FEATURES.get(protocol, ())


def repeat_invocation(protocol, data):
	"""True when the hook payload DATA of PROTOCOL is a repeat of a per-turn event within the same turn (Provider.repeat_invocation)."""
	owner = protocol_owner(protocol)
	return bool(owner and owner.repeat_invocation(protocol, data))


def shell_default(protocol, data, config):
	"""Return the configured default decision for a shell call in the normalized payload DATA of PROTOCOL, or None (Provider.shell_default)."""
	owner = protocol_owner(protocol)
	return owner.shell_default(protocol, data, config) if owner else None


def detect_hook_protocol(data):
	"""Detect the caller's hook wire format from its JSON payload: the protocol name of the first provider that recognises it
	(providers are asked in HOOK_DETECT_PRIORITY order), else the default format (the first protocol of DEFAULT_PROVIDER)."""
	default = default_protocol()
	if not isinstance(data, dict):
		return default
	for prov in sorted(providers(), key=lambda p: p.HOOK_DETECT_PRIORITY):
		proto = prov.detect_protocol(data)
		if proto:
			return proto
	return default


def canonical_tool_name(name):
	"""Map a provider-specific tool name to the Claude-style canonical name (`run_command` -> `Bash`); unknown names pass through."""
	if not name:
		return ""
	return _TOOL_ALIASES.get(name, name)


def normalize_hook_payload(data):
	"""Return (protocol, normalized_dict) with Claude-compatible keys plus original fields preserved; a `tool_input` that is not a JSON
	object (null, string, list) becomes {} so every hook can call .get() on it."""
	proto, norm = _normalize_hook_payload(data)
	if "tool_input" in norm and not isinstance(norm["tool_input"], dict):
		norm["tool_input"] = {}
	return proto, norm


def _normalize_hook_payload(data):
	"""Return (protocol, normalized_dict) with Claude-compatible keys plus original fields preserved."""
	if not isinstance(data, dict):
		return _default_hook_provider().PROTOCOLS[0], {}
	proto = detect_hook_protocol(data)
	norm = dict(data)
	norm["_protocol"] = proto
	owner = protocol_owner(proto)
	if owner is not None:
		done = owner.normalize(proto, data, norm)	# a provider with its own payload shape fills the Claude-style keys; None = use the shared shape
		if done is not None:
			return proto, done
	if owner is not None and proto != _default_hook_provider().PROTOCOLS[0]:
		raw_tool = data.get("tool_name") or data.get("toolName") or ""
		raw_inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
		if not raw_inp and isinstance(data.get("toolArgs"), str):
			try:
				raw_inp = json.loads(data["toolArgs"])
			except Exception:
				raw_inp = {}
		elif not raw_inp and isinstance(data.get("toolArgs"), dict):
			raw_inp = data["toolArgs"]
		canon = canonical_tool_name(raw_tool)
		inp = dict(raw_inp)
		if not owner.normalize_tool(raw_tool, inp, raw_inp):
			if raw_tool in _COMMAND_TOOLS:
				inp.setdefault("command", raw_inp.get("command") or raw_inp.get("cmd") or "")
			elif raw_tool in _FILE_TOOLS:
				inp.setdefault("file_path", raw_inp.get("file_path") or raw_inp.get("path") or raw_inp.get("file") or "")
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		owner.normalize_extra(data, norm)
	return proto, norm


def _emitter(protocol):
	"""Return the provider that answers hooks of PROTOCOL: its owner, else the default-format provider (Provider.emit_* defaults)."""
	return protocol_owner(protocol) or _default_hook_provider()


def emit_pre_tool_result(protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
	"""Write PreToolUse response in PROTOCOL's native format and return process exit code."""
	return _emitter(protocol).emit_pre_tool(protocol, denied_reason, allow_reason, default_decision)


def emit_pre_tool_context(protocol, text):
	"""Answer a PreToolUse hook in PROTOCOL's format: allow the call and add TEXT to the context. Returns the exit code 0."""
	return _emitter(protocol).emit_pre_tool_context(protocol, text)


def emit_post_tool_noop(protocol):
	"""Answer a PostToolUse hook that has nothing to say in PROTOCOL's format (`{}` for some, no output elsewhere). Returns the exit code 0."""
	return _emitter(protocol).emit_post_tool_noop(protocol)


def emit_context_injection(protocol, event_name, text):
	"""Emit injected context for SessionStart / UserPromptSubmit / PreInvocation / PostToolUse."""
	return _emitter(protocol).emit_context(protocol, event_name, text)


NUDGE_TTL_SECONDS = 2 * 3600	# T80: a queued nudge older than this is dropped (a stale command must not fire in a later, unrelated session)


class file_lock:
	"""Exclusive lock on `<path>.lock` for a read-modify-write of the shared file PATH. Raises state_files.LockTimeout when another
	process holds it for 2 s; the body runs without the lock only when the lock file cannot be opened. For plugins; kit code uses
	state_files.locked."""

	def __init__(self, path):
		"""Remember the lock file name for PATH."""
		self.path = path + ".lock"
		self.f = None

	def __enter__(self):
		"""Open the lock file and wait up to 2 s for the exclusive lock."""
		held = True
		try:
			os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
			self.f = open(self.path, "a+")
			held = PC.lock_ex(self.f, timeout=2.0)
		except Exception:
			pass
		if not held:
			self.__exit__()
			raise PC.state_files().LockTimeout("%s is locked by another process (waited 2 s)" % self.path)
		return self

	def __exit__(self, *exc):
		"""Close the lock file, which releases the lock."""
		try:
			if self.f:
				self.f.close()
		except Exception:
			pass


def keep_damaged(path):
	"""Move the unreadable state file PATH aside to `<path>.damaged-<time>` so a rewrite does not destroy it; returns the new name or None."""
	aside = "%s.damaged-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
	try:
		PC.replace_atomic(path, aside)
		return aside
	except OSError:
		return None


def locked_json_update(path, update, default=None, hook=True):
	"""Read the JSON file PATH (DEFAULT, or {}, when missing or corrupt), call UPDATE(state), write the result atomically; returns the new state.

	UPDATE may mutate the state in place and return None, or return a replacement. The whole step runs under the lock `<path>.lock`, so
	parallel hooks do not lose each other's updates. A corrupt file is copied to `<path>.damaged-<time>` before the new state is written.
	With HOOK (default) nothing is raised: without the lock, or with a file that cannot be read or written, the file stays untouched and
	the state is still returned. HOOK false (commands): these cases raise OSError. See state_files.update_json.
	"""
	def run(state):
		"""UPDATE with "mutated in place" (None) turned into the state."""
		result = update(state)
		return state if result is None else result
	return PC.state_files().update_json(path, run, default, hook=hook, fsync=False, tag="damaged", replace=replace_retry)


def queue_nudge(protocol, state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
	"""Queue a short PostToolUse nudge to inject on the next turn of a PROTOCOL with the "queued_nudges" feature (else nothing happens);
	entries expire after TTL seconds (default NUDGE_TTL_SECONDS)."""
	if protocol_has(protocol, "queued_nudges"):
		protocol_owner(protocol).queue_nudge(state_dir, session_id, msg, max_per_session, ttl, now)


def pop_nudges(protocol, state_dir, session_id, ttl=None, now=None):
	"""Pop and return the queued nudges of SESSION_ID (list of strings) for a PROTOCOL with the "queued_nudges" feature, else []."""
	if not protocol_has(protocol, "queued_nudges"):
		return []
	return protocol_owner(protocol).pop_nudges(state_dir, session_id, ttl, now)


def queue_antigravity_nudge(state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
	"""Queue a short PostToolUse nudge for Antigravity to inject on the next PreInvocation (entries expire after TTL seconds, default 2 h)."""
	return queue_nudge("antigravity", state_dir, session_id, msg, max_per_session, ttl, now)


def pop_antigravity_nudges(state_dir, session_id, ttl=None, now=None):
	"""Pop and return any queued PostToolUse nudges for SESSION_ID (list of strings); nudges older than TTL (default 2 h) are dropped."""
	return pop_nudges("antigravity", state_dir, session_id, ttl, now)


def emit_stop_reminder(protocol, text, block=False):
	"""Emit a Stop-hook reminder TEXT in the protocol's native format (a blocking reply when BLOCK). Returns the exit code 0."""
	return _emitter(protocol).emit_stop(protocol, text, block)


# ---- Multi-Provider Transcript Discovery & Normalization ----

def claude_projects_dir(project_dir):
	"""Return the folder where Claude Code keeps the transcripts of PROJECT_DIR (Provider.transcript_dir); public for other kit modules."""
	return provider("claude").transcript_dir(project_dir)


_PROJ_MENTION_CACHE = {}
_PROJ_MENTION_CACHE_FILE = None
_PROJ_MENTION_CACHE_DIRTY = False


def _project_mention_cache_path(project_dir):
	"""Return the file that caches which transcripts mention PROJECT_DIR (in the state folder), or None when there is no state folder."""
	sd = env_state_dir()
	if sd and os.path.isdir(sd):
		return os.path.join(sd, "session-project-cache.json")
	local_sd = os.path.join(os.path.abspath(project_dir), "session-master-kit", ".state")
	if os.path.isdir(local_sd) and os.listdir(local_sd) != ["pycache"]:	# a folder with only compiled code (kit_loader.py) is no state folder
		return os.path.join(local_sd, "session-project-cache.json")
	return None


def _load_project_mention_cache(project_dir):
	"""Load the project-mention cache of PROJECT_DIR into memory once per cache file."""
	global _PROJ_MENTION_CACHE, _PROJ_MENTION_CACHE_FILE
	cp = _project_mention_cache_path(project_dir)
	if not cp or cp == _PROJ_MENTION_CACHE_FILE:
		return
	_PROJ_MENTION_CACHE_FILE = cp
	try:
		with open(cp, encoding="utf-8") as f:
			d = json.load(f)
		if isinstance(d, dict):
			_PROJ_MENTION_CACHE = d
	except Exception:
		_PROJ_MENTION_CACHE = {}


def _flush_project_mention_cache():
	"""Write the project-mention cache to disk when it changed, keeping at most the newest 400 entries once it passes 500."""
	global _PROJ_MENTION_CACHE_DIRTY
	if not _PROJ_MENTION_CACHE_DIRTY or not _PROJ_MENTION_CACHE_FILE:
		return
	try:
		if len(_PROJ_MENTION_CACHE) > 500:
			keys = list(_PROJ_MENTION_CACHE.keys())[-400:]
			trimmed = {k: _PROJ_MENTION_CACHE[k] for k in keys}
		else:
			trimmed = _PROJ_MENTION_CACHE
		write_atomic(_PROJ_MENTION_CACHE_FILE, json.dumps(trimmed), fsync=False)
		_PROJ_MENTION_CACHE_DIRTY = False
	except Exception:
		pass


def _file_mentions_project(path, project_dir, head_bytes=131072):
	"""Return True when the first `head_bytes` of the file `path` contain the project path as a whole path (not a longer prefix match).

	Results are cached per file, keyed by size and modification time.
	"""
	global _PROJ_MENTION_CACHE_DIRTY
	norm_p = PC.strip_trailing_sep(os.path.abspath(project_dir))
	_load_project_mention_cache(norm_p)
	try:
		st = os.stat(path)
		sz = st.st_size
		mt = int(st.st_mtime)
	except OSError:
		return False
	ckey = f"v4|{path}|{norm_p}|{head_bytes}"	# v4: older rows were also written for sessions that fit other projects (v3: boundary-aware match)
	ent = _PROJ_MENTION_CACHE.get(ckey)
	if isinstance(ent, dict):
		# Once file exceeds head_bytes, first head_bytes are immutable; otherwise validate size+mtime
		if ent.get("match") is True:
			return True
		if sz >= head_bytes and int(ent.get("sz") or 0) >= head_bytes:
			return False
		if int(ent.get("sz") or -1) == sz and int(ent.get("mt") or -1) == mt:
			return False
	try:
		with open(path, "rb") as f:
			chunk = f.read(head_bytes).decode("utf-8", "replace")
	except OSError:
		return False
	# 10.8.1: the path must end at a quote, separator, whitespace or end of text: /x/proj never matches /x/proj-b
	matched = any(re.search(re.escape(c) + r"(?=[\"'/\\\s,}\]]|$)", chunk)
	              for c in dict.fromkeys((norm_p, PC.posix_path(norm_p), json.dumps(norm_p)[1:-1])) if c)
	_PROJ_MENTION_CACHE[ckey] = {"match": matched, "sz": sz, "mt": mt}
	_PROJ_MENTION_CACHE_DIRTY = True
	return matched


_CWD_CACHE = {}


def transcript_cwd(path):
	"""Return the working folder a JSONL transcript starts in (the first `cwd` of its first records, also inside `payload`), or None.

	Only the first lines are read. A found folder never changes; a miss is tried again once the file has grown.
	"""
	try:
		size = os.path.getsize(path)
	except OSError:
		return None
	ent = _CWD_CACHE.get(path)
	if ent and (ent[1] or ent[0] == size):
		return ent[1]
	cwd = None
	try:
		with open(path, "rb") as f:
			for _ in range(12):
				line = f.readline(4194304)
				if not line:
					break
				try:
					rec = json.loads(line.decode("utf-8", "replace"))
				except ValueError:
					continue
				pay = rec.get("payload") if isinstance(rec, dict) else None
				val = rec.get("cwd") if isinstance(rec, dict) else None
				val = val or (pay.get("cwd") if isinstance(pay, dict) else None)
				if isinstance(val, str) and val:
					cwd = val
					break
	except OSError:
		return None
	_CWD_CACHE[path] = (size, cwd)
	return cwd


_KNOWN = {}	# state_root() -> (time, project folders): asked once per transcript


def known_project_dirs():
	"""Return the project folders the kit knows on this machine: the owners of the default state folders (read again after 10 s)."""
	root = state_root()
	at, dirs = _KNOWN.get(root, (None, []))
	if at is None or time.monotonic() - at > 10:
		try:
			dirs = [x for x in (state_owner(os.path.join(root, name)) for name in os.listdir(root)) if x]
		except OSError:
			dirs = []
		_KNOWN[root] = (time.monotonic(), dirs)
	return dirs


def _inside_either(path, folder):
	"""True when PATH is FOLDER or lies below it, by the path as written or by the resolved paths."""
	return path_inside(path, folder) or path_inside(os.path.realpath(path), os.path.realpath(folder))


def _same_dir(a, b):
	"""True when the folders A and B are the same, by the path as written or resolved."""
	return PC.strip_trailing_sep(os.path.abspath(a)) == PC.strip_trailing_sep(os.path.abspath(b)) or os.path.realpath(a) == os.path.realpath(b)


def cwd_belongs(cwd, project_dir):
	"""True when the working folder CWD is PROJECT_DIR or lies inside it and no deeper known kit project holds it."""
	if not _inside_either(cwd, project_dir):
		return False
	return not any(not _same_dir(q, project_dir) and _inside_either(q, project_dir) and _inside_either(cwd, q) for q in known_project_dirs())


def transcript_fits_project(path, project_dir, head_bytes=131072):
	"""True when the transcript PATH belongs to PROJECT_DIR: its working folder decides; without one, the file counts only when
	it names PROJECT_DIR and no other known kit project."""
	cwd = transcript_cwd(path)
	if cwd:
		return cwd_belongs(cwd, project_dir)
	if not _file_mentions_project(path, project_dir, head_bytes=head_bytes):
		return False
	return not any(not _same_dir(q, project_dir) and _file_mentions_project(path, q, head_bytes=head_bytes) for q in known_project_dirs())


def discover_sessions(project_dir, provider=None):
	"""Discover session transcripts for PROJECT_DIR across providers (each provider finds its own, Provider.discover).

	Returns list of dicts: {provider, sid, main_path, mtime, files: [(path, kind), ...]}.
	"""
	provs = providers()
	exclusive = [p for p in provs if p.TRANSCRIPT_EXCLUSIVE_OVERRIDE]
	if provider in PROVIDERS:
		wanted = {provider}
	elif exclusive and all(any(os.environ.get(k) for k in p.TRANSCRIPT_DIR_ENVS) for p in exclusive) and not any(
			os.environ.get(k) for p in provs if p not in exclusive for k in p.TRANSCRIPT_DIR_ENVS):
		wanted = {p.NAME for p in exclusive}
	else:
		wanted = set(PROVIDERS)
	sessions = []
	for p in provs:
		if p.NAME in wanted:
			sessions.extend(p.discover(project_dir))
	_flush_project_mention_cache()
	sessions.sort(key=lambda s: s["mtime"], reverse=True)
	return sessions


def provider_of_format(fmt):
	"""Return the provider that writes the transcript format FMT (the DEFAULT_TRANSCRIPT provider for an unknown format)."""
	for p in providers():
		if fmt in p.TRANSCRIPT_FORMATS:
			return p
	return next((p for p in providers() if p.DEFAULT_TRANSCRIPT), None)


def detect_transcript_format(path):
	"""Sniff the transcript file format: the format name a provider recognises in the file, else the default transcript format."""
	provs = sorted(providers(), key=lambda p: p.SNIFF_PRIORITY)
	for p in provs:
		fmt = p.sniff_path(path)
		if fmt:
			return fmt
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			for _ in range(10):
				line = f.readline()
				if not line:
					break
				line = line.strip()
				if not line:
					continue
				r = json.loads(line)
				if not isinstance(r, dict):
					continue
				for p in provs:
					fmt = p.sniff_record(r)
					if fmt:
						return fmt
	except Exception:
		pass
	dflt = provider_of_format(None)
	return dflt.TRANSCRIPT_FORMATS[0] if dflt is not None and dflt.TRANSCRIPT_FORMATS else DEFAULT_PROVIDER


def provider_id_of_format(fmt):
	"""Return the id of the provider that writes the transcript format FMT (DEFAULT_PROVIDER when no provider is loaded)."""
	p = provider_of_format(fmt)
	return p.NAME if p is not None else DEFAULT_PROVIDER


def provider_of_transcript(path):
	"""Map the transcript file format to the provider id that wrote it."""
	return provider_id_of_format(detect_transcript_format(path))


def has_event_parser(fmt):
	"""True when the provider of the transcript format FMT turns it into normalized events (Provider.EVENT_FORMATS)."""
	p = provider_of_format(fmt)
	return bool(p) and fmt in p.EVENT_FORMATS


def parse_transcript(fmt, path, include_timing=False, include_agents=False):
	"""Return the normalized events of the transcript PATH of format FMT (Provider.parse_events), or [] for a format without a parser."""
	if not has_event_parser(fmt):
		return []
	return provider_of_format(fmt).parse_events(fmt, path, include_timing=include_timing, include_agents=include_agents)


def has_usage_lines(fmt):
	"""True when the token usage of the transcript format FMT is read line by line (Provider.USAGE_LINE_FORMATS, usage_rows)."""
	p = provider_of_format(fmt)
	return bool(p) and fmt in p.USAGE_LINE_FORMATS


def record_items(record):
	"""Return the readable parts of a transcript record from the first provider that knows its shape (Provider.record_items), else None."""
	for p in sorted(iter_providers(), key=lambda p: p.SNIFF_PRIORITY):
		items = p.record_items(record)
		if items is not None:
			return items
	return None


def is_agent_transcript(path, first=None):
	"""True when a provider recognises the transcript PATH (FIRST = its first record, when known) as one of a sub-agent."""
	return any(p.is_agent_transcript(path, first) for p in iter_providers())


def agent_transcript_path(main_path, session_id, agent_id):
	"""Return the existing transcript of the sub-agent AGENT_ID started from the main transcript MAIN_PATH, or ""."""
	return next(filter(None, (p.agent_transcript_path(main_path, session_id, agent_id) for p in iter_providers())), "")


def transcript_agent_id(path):
	"""Return the sub-agent id the transcript file name PATH carries (Provider.transcript_agent_id), or ""."""
	return next(filter(None, (p.transcript_agent_id(path) for p in iter_providers())), "")


def hook_agent_id(data):
	"""Return the sub-agent id of the normalised hook payload DATA (Provider.hook_agent_id of the provider owning its protocol), or ""."""
	owner = protocol_owner(data.get("_protocol")) if isinstance(data, dict) else None
	return (owner.hook_agent_id(data) if owner else "") or ""


def has_session_prefix(key):
	"""True when the session key KEY starts with a prefix all sessions of its host share (Provider.SESSION_KEY_PREFIX)."""
	return any(p.SESSION_KEY_PREFIX and key.startswith(p.SESSION_KEY_PREFIX) for p in iter_providers())


def is_session_key(key, session_id):
	"""True when the transcript key KEY belongs to the session SESSION_ID: equal, or a prefixed key that ends in "-<session id>"."""
	return bool(session_id) and (key == session_id or (has_session_prefix(key) and key.endswith("-" + session_id)))


def resolve_provider_limits(cfg, path=None, defaults=None, provider=None):
	"""Merge base CFG with CFG['by_provider'][provider] when present (10.5.0)."""
	out = dict(defaults or {})
	if isinstance(cfg, dict):
		for k, v in cfg.items():
			if k != "by_provider":
				out[k] = v
		bp = cfg.get("by_provider")
		if isinstance(bp, dict):
			prov = provider or (provider_of_transcript(path) if path else (env_provider_hint() or DEFAULT_PROVIDER))
			sub = bp.get(prov)
			if isinstance(sub, dict):
				out.update(sub)
	return out


AGENT_CAP = 200000	# context limit of a sub-agent without a configured one
AGENT_CAP_ROOM = 50000	# room a general limit leaves below a known model window, else the host compacts before the limit is reached
BRIEF_CONTEXT_LINE = re.compile(r"(?m)^[ \t]*CONTEXT: ([\d,]+) tokens \(([^\r\n]*)\)\.[ \t]*\r?$")


def agent_context_ceiling(config, model=None):
	"""Upper bound for estimated and manual per-agent caps, including the model's context window."""
	cfg = config.get("context_cap")
	maximum = safe_int(cfg.get("max_agent_tokens"), 400000) if isinstance(cfg, dict) else 400000
	ceiling = maximum if maximum > 0 else 400000
	if model:
		tuning = _context_tuning_module()
		window = tuning.model_window(model, tuning.tune_config(config)["model_windows"])
		if window:
			ceiling = min(ceiling, window - AGENT_CAP_ROOM if window > 2 * AGENT_CAP_ROOM else window)
	return ceiling


def brief_context_limit(text):
	"""Recover an assigned limit from the generated CONTEXT line, leaving default limits unset."""
	match = BRIEF_CONTEXT_LINE.search(text)
	if match and match[2].startswith(("manual override", "estimate: ")):
		tokens = safe_int(match[1].replace(",", ""), 0)
		if tokens > 0:
			return {"tokens": tokens, "reason": match[2]}
	return {}


def agent_context_rows(state):
	"""Read the active agent registrations that carry a per-agent cap."""
	rows = PC.state_files().read_json(os.path.join(state, "procs.json"), [], kind=list)
	return [r for r in rows if isinstance(r, dict) and r.get("kind") == "agent" and not (r.get("done") or r.get("archived"))
	        and isinstance(r.get("context_limit"), dict) and type(r["context_limit"].get("tokens")) is int and r["context_limit"]["tokens"] > 0]


def agent_limits(config, provider, model=None, settings=None, agent_cap=None):
	"""Return (context limit in tokens, strong factor) of a sub-agent of PROVIDER that runs MODEL.

	Limit, highest priority first: CONTEXT_CAP_TOKENS, the assigned AGENT_CAP, `context_cap.by_model` (longest matching model key), the
	dashboard's provider_rules.<provider>.agent_context, context_cap.by_provider, context_cap.tokens, AGENT_CAP. A limit that is not
	set for the model stays AGENT_CAP_ROOM below the model's context window when that window is known. Bad values are skipped.
	"""
	cap = config.get("context_cap")
	lim = resolve_provider_limits(cap, provider=provider)
	tuning = _context_tuning_module() if model else None
	by_model = lim.get("by_model") if isinstance(lim.get("by_model"), dict) else {}
	own = {}
	for key in sorted(by_model, key=len, reverse=True) if tuning else ():
		if key and isinstance(by_model[key], dict) and tuning._key_in_name(key.lower(), str(model).lower()):
			own = by_model[key]
			break
	factor = safe_float(own.get("strong_factor"), safe_float(lim.get("strong_factor"), 1.5))
	env = safe_int(os.environ.get("CONTEXT_CAP_TOKENS"), 0)
	if env > 0:
		return env, factor
	if type(agent_cap) is int and agent_cap > 0:
		return min(agent_cap, agent_context_ceiling(config, model)), factor
	tokens = safe_int(own.get("tokens"), 0)
	if tokens > 0:
		return tokens, factor
	rules = (settings or {}).get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	base = cap if isinstance(cap, dict) else {}
	for value in (rule.get("agent_context") if isinstance(rule, dict) else None, lim.get("tokens"), base.get("tokens"), AGENT_CAP):
		tokens = safe_int(value, 0)
		if tokens > 0:
			break
	window = tuning.model_window(model) if tuning else None
	if window and window > 2 * AGENT_CAP_ROOM:
		tokens = min(tokens, window - AGENT_CAP_ROOM)
	return tokens, factor


def context_limits(provider, config, settings, model=None, state=None):
	"""Return the role-specific token limits shared by the dashboard and the hooks (`agent_context`: the provider's, see agent_limits()).

	Master limits, highest priority first: the limit applied to MODEL (dashboard button or `master.py context-tune --apply`, stored in
	<STATE>/context-limits.json with its soft limit; only when MODEL and STATE are given; works with the tuning off), the dashboard's
	provider_rules.<provider>.master_context / master_soft (provider-wide), the active limit of an older tuning run for MODEL (not
	applied; only with `context_tuning.enabled`), then main_context(.by_provider) of the config, then 200000 / 300000. The tuning
	itself only recommends. A soft limit is never above its hard limit.
	"""
	main = resolve_provider_limits(config.get("main_context"), provider=provider, defaults={"soft": 200000, "hard": 300000})
	rules = settings.get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	rule = rule if isinstance(rule, dict) else {}
	def limit(key, default):
		"""Return the positive integer the provider rule sets for KEY, else DEFAULT."""
		value = rule.get(key)
		return value if type(value) is int and value > 0 else int(default)
	soft_base, hard_base, tuned, applied = int(main["soft"]), int(main["hard"]), None, None
	if model and state:
		applied = _applied_limits(state, model)
		tuned = None if applied else _tuned_limits(state, model, config)
		if tuned:
			soft_base, hard_base = tuned
	if applied:
		hard, soft = applied[1], applied[0]
	else:
		hard, soft = limit("master_context", hard_base), limit("master_soft", soft_base)
	out = {"master_context": hard, "master_soft": min(soft, hard),
	       "agent_context": agent_limits(config, provider, settings=settings)[0], "task_loop_enabled": rule.get("task_loop_enabled") is not False}
	if applied:
		out["applied"] = True
	elif tuned and type(rule.get("master_context")) is not int:
		out["tuned"] = True
	return out


_CONTEXT_TUNING_MODULE = []	# one-element cache: the loaded context_tuning module (or None when it cannot be loaded)


def _context_tuning_module():
	"""Load context_tuning.py from the kit folder once per process; None when it is missing or fails to load."""
	if _CONTEXT_TUNING_MODULE:
		return _CONTEXT_TUNING_MODULE[0]
	mod = None
	try:
		import importlib.util
		path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "context_tuning.py")
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _KL.spec("session_master_context_tuning", path)
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
			mod._REGISTRY = _Self()	# context_tuning reads the provider tables from this registry instead of loading another copy
		finally:
			sys.dont_write_bytecode = prev
	except Exception:
		mod = None
	_CONTEXT_TUNING_MODULE.append(mod)
	return mod


def _applied_limits(state, model):
	"""Return (soft, hard) applied for MODEL from context_tuning.py, or None (module missing, nothing applied)."""
	mod = _context_tuning_module()
	if mod is None:
		return None
	try:
		return mod.applied_limits(state, model)
	except Exception:
		return None


def _tuned_limits(state, model, config):
	"""Return (soft, hard) of the active limit of MODEL from context_tuning.py, or None (module missing, no limit, unapplied and tuning off)."""
	mod = _context_tuning_module()
	if mod is None:
		return None
	try:
		return mod.tuned_limits(state, model, config)
	except Exception:
		return None


def model_rates(model, pricing_cfg=None):
	"""Return (input, cache_read, cache_creation, output) USD per 1M tokens for MODEL, or None when no price matches.

	Config "pricing" wins over DEFAULT_PRICING; the longest key contained in the model id matches.
	"""
	model = str(model or "").lower()
	if isinstance(pricing_cfg, dict):
		for k in sorted(pricing_cfg.keys(), key=len, reverse=True):
			if k.lower() in model:
				v = pricing_cfg[k]
				if isinstance(v, dict):
					return (float(v.get("input", 0)), float(v.get("cache_read", 0)),
					        float(v.get("cache_creation", v.get("input", 0))), float(v.get("output", 0)))
				if isinstance(v, (list, tuple)) and len(v) >= 4:
					return tuple(float(x) for x in v[:4])
				break
	for k in sorted(DEFAULT_PRICING.keys(), key=len, reverse=True):
		if k in model:
			return DEFAULT_PRICING[k]
	return None


def estimate_usd(row, pricing_cfg=None):
	"""Estimate USD spend for a session-stats ledger row using config 'pricing' or DEFAULT_PRICING; 0.0 when the model has no price (10.5.0)."""
	if not isinstance(row, dict):
		return 0.0
	rates = model_rates(row.get("model"), pricing_cfg)
	if rates is None:
		return 0.0
	r_in, r_cr, r_cc, r_out = rates
	return ((float(row.get("input") or 0) * r_in
	         + float(row.get("cache_read") or 0) * r_cr
	         + float(row.get("cache_creation") or 0) * r_cc
	         + float(row.get("output") or 0) * r_out) / 1_000_000.0)


def record_guard_event(state, guard, data, pricing=None, over_cap=None):
	"""Advisory post-tool hooks cannot verify prevented reads. Keep only counts and a replay key."""
	try:
		row = {"ts": time.time(), "guard": guard, "tokens_saved": 0, "usd_saved": 0.0}
		call_id = data.get("tool_use_id") or data.get("tool_call_id") or (data.get("toolCall") or {}).get("id")
		if call_id:
			key = json.dumps([data.get("session_id"), call_id, guard])
			row["event_id"] = hashlib.sha256(key.encode()).hexdigest()
		if guard == "reread":
			result = data.get("tool_response")
			if isinstance(result, dict):
				result = (result.get("file") or result)
				if isinstance(result, dict):
					result = result.get("content") or result.get("text")
			if isinstance(result, str) and result:
				tokens = (len(result) + 3) // 4
				row["potential_tokens"] = tokens
				row["potential_usd"] = estimate_usd({"model": data.get("model"), "input": tokens}, pricing) or None
		if over_cap is not None:
			row["over_cap"] = over_cap
		with open(os.path.join(state, "guard-savings.jsonl"), "a", encoding="utf-8") as f:
			f.write(json.dumps(row) + "\n")
	except (OSError, TypeError, ValueError, AttributeError):
		pass  # Telemetry must never change the hook response.


def _inclusive_input(inp, cached):
	"""10.8.1: Codex `input_tokens` and Gemini `input` (promptTokenCount) already INCLUDE the cached part (cached <= input). Returns
	(context tokens, uncached input). A record with cached > input is treated as separate counts (input + cached)."""
	inp, cached = int(inp or 0), int(cached or 0)
	if cached <= inp:
		return inp, inp - cached
	return inp + cached, inp


def _records_newest_first(path, prov, fmt, nbytes):
	"""Yield the records of the transcript PATH (format FMT of provider PROV), newest first; nothing when it cannot be read.

	A format that is one JSON document (DOC_FORMATS) is walked message by message, any other as JSON lines of the last NBYTES.
	"""
	if fmt in prov.DOC_FORMATS:
		yield from prov.doc_messages(path)
		return
	try:
		with open(path, "rb") as fh:
			fh.seek(0, 2)
			size = fh.tell()
			fh.seek(max(0, size - nbytes))
			lines = fh.read().decode("utf-8", "replace").splitlines()
	except OSError:
		return
	for line in reversed(lines):
		try:
			r = json.loads(line)
		except Exception:
			continue
		if isinstance(r, dict):
			yield r


def context_over_since(path, limit, main_only=True, nbytes=8388608):
	"""UTC epoch seconds of the first request of the newest unbroken run of requests with a context >= LIMIT tokens, or None.

	A compaction or a request below LIMIT ends the run. None: the last request is below LIMIT, or the transcript has no usable record.
	"""
	fmt = detect_transcript_format(path)
	prov = provider_of_format(fmt)
	since = None
	if prov is None:
		return None
	try:
		for r in _records_newest_first(path, prov, fmt, nbytes):
			ctx = prov.ctx_from_record(fmt, r, main_only)
			if ctx is None:
				continue
			if ctx[0] < limit:
				break
			ts = prov.ts_from_record(fmt, r, main_only)
			if ts and ts[0]:
				since = ts[0]
	except Exception:
		pass
	return since


def _last_record(path, fn, nbytes, default, main_only=False, tail=True, fmt=None):
	"""Run the provider's record function FN ("ctx_from_record", ...) over the newest records of the transcript PATH, newest first.

	The first record for which it returns a 1-tuple gives the answer; DEFAULT when none does or the file cannot be read.
	"""
	fmt = fmt or detect_transcript_format(path)
	prov = provider_of_format(fmt)
	if prov is None:
		return default
	f = getattr(prov, fn)	# one of the Provider.*_from_record methods
	try:
		for r in _records_newest_first(path, prov, fmt, nbytes):
			res = f(fmt, r, main_only)
			if res is not None:
				return res[0]
	except Exception:
		pass
	return default


def last_context_tokens(path, main_only=False, nbytes=524288):
	"""Return the last request's total context tokens (input + cache_read + cache_creation) for any provider."""
	return _last_record(path, "ctx_from_record", nbytes, 0, main_only)


def last_model(path, main_only=True, nbytes=262144, fmt=None):
	"""Return the last real request's model id or "". Pass the known format FMT to skip reading the transcript header."""
	return _last_record(path, "model_from_record", nbytes, "", main_only, fmt=fmt)


def _iso_to_epoch(s):
	"""Return the UTC epoch seconds of the ISO-8601 timestamp S (second precision), or None when it does not parse."""
	if not s:
		return None
	try:
		return float(calendar.timegm(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S")))
	except Exception:
		return None


def last_request_timestamp(path, main_only=False, nbytes=524288):
	"""Return UTC epoch seconds of the last model turn/request in PATH, or None."""
	return _last_record(path, "ts_from_record", nbytes, None, main_only)


def last_assistant_text(path, nbytes=262144):
	"""Return text of the last assistant message of the transcript PATH ("" when there is none)."""
	return _last_record(path, "text_from_record", nbytes, "", False)


def parse_antigravity_transcript(path):
	"""Return the list of normalized events of an Antigravity transcript.jsonl for session-stats.py (empty when unreadable)."""
	return parse_transcript("antigravity", path)


def parse_gemini_cli_transcript(path):
	"""Return the list of normalized events of a Gemini CLI session-*.json file (empty when unreadable)."""
	return parse_transcript("gemini-cli", path)


def parse_codex_transcript(path, include_timing=False, include_agents=False):
	"""Return the list of normalized events of an OpenAI Codex / GPT session JSONL file (empty when unreadable)."""
	return parse_transcript("codex", path, include_timing=include_timing, include_agents=include_agents)


def infer_provider_from_model(model_name):
	"""Return the provider id a model id belongs to ("ollama", "claude", "gemini", "gpt", ...), or "" when unknown.

	Each provider claims model ids (Provider.claims_model), asked in CLAIM_PRIORITY order; a local `name:tag` id (or an `ollama/`
	prefix) is checked first, so `gpt-oss:20b` is an Ollama model.
	"""
	m = str(model_name or "").strip().lower()
	if not m:
		return ""
	for prov in sorted(providers(), key=lambda p: p.CLAIM_PRIORITY):
		if prov.claims_model(m):
			return prov.NAME
	return ""
