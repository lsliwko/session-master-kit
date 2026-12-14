#!/usr/bin/env python3
"""Multi-provider adapter layer for session-master-kit.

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
import time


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
	"""os.replace(TMP, DST), retried on PermissionError for up to SECONDS (default RETRY_SECONDS)."""
	deadline = time.time() + (RETRY_SECONDS if seconds is None else seconds)
	n = 0
	while True:
		try:
			os.replace(tmp, dst)
			return
		except PermissionError:
			if time.time() >= deadline:
				raise
			time.sleep(_retry_sleep(n))
			n += 1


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


_TMP_SEQ = __import__("itertools").count()


def write_atomic(path, data, fsync=True):
	"""Write DATA (str or bytes) to a unique sibling temp file, fsync it, then replace_retry() it into PATH; the temp file is removed on error."""
	os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
	tmp = "%s.tmp.%d.%d.%d" % (path, os.getpid(), int(time.time() * 1e6), next(_TMP_SEQ))	# unique per process and per call
	raw = data.encode("utf-8") if isinstance(data, str) else data
	try:
		with open(tmp, "wb") as f:
			f.write(raw)
			if fsync:
				f.flush()
				os.fsync(f.fileno())
		replace_retry(tmp, path)
	except BaseException:
		try:
			os.unlink(tmp)
		except OSError:
			pass
		raise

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

PROVIDER_METADATA = {
	"claude": {
		"label": "Claude Code",
		"hooks_file": ".claude/settings.json",
		"bins": ("claude",),
		"dirs": ("~/.claude",),
		"envs": ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_PID", "ANTHROPIC_API_KEY"),
		"subagent_cli": "claude -p",
	},
	"gemini": {
		"label": "Gemini / Antigravity",
		"hooks_file": ".agents/hooks.json",
		"bins": ("agy", "gemini", "antigravity"),
		"dirs": ("~/.gemini",),
		"envs": ("ANTIGRAVITY_CONVERSATION_ID", "GEMINI_SESSION_ID", "GEMINI_API_KEY"),
		"subagent_cli": "gemini -p",
	},
	"gpt": {
		"label": "OpenAI / Codex (GPT)",
		"hooks_file": ".codex/hooks.json",
		"bins": ("codex", "codex-cli"),
		"dirs": ("~/.codex",),
		"envs": ("CODEX_SESSION_ID", "OPENAI_SESSION_ID", "OPENAI_API_KEY"),
		"subagent_cli": "codex exec",
	},
	"cursor": {
		"label": "Cursor Agent",
		"hooks_file": ".cursor/hooks.json",
		"bins": ("cursor-agent", "cursor"),
		"dirs": ("~/.cursor",),
		"envs": ("CURSOR_SESSION_ID", "CURSOR_TRACE_ID"),
	},
	"windsurf": {
		"label": "Windsurf / Cascade",
		"hooks_file": ".windsurf/hooks.json",
		"bins": ("windsurf",),
		"dirs": ("~/.codeium/windsurf", "~/.windsurf"),
		"envs": ("WINDSURF_SESSION_ID", "CASCADE_SESSION_ID"),
	},
	"cline": {
		"label": "Cline / Roo Code",
		"hooks_file": ".clinerules / VS Code",
		"bins": ("cline", "roo"),
		"dirs": ("~/.cline", "~/.roo-code"),
		"envs": ("CLINE_TASK_ID", "ROO_TASK_ID"),
	},
	"opencode": {
		"label": "OpenCode",
		"hooks_file": ".opencode/opencode.json",
		"bins": ("opencode", "/opt/homebrew/bin/opencode", "/usr/local/bin/opencode", "~/.opencode/bin/opencode"),
		"dirs": ("~/.local/share/opencode", "~/.config/opencode"),
		"envs": ("OPENCODE_SESSION_ID",),
		"subagent_cli": "opencode run",
	},
	"aider": {
		"label": "Aider",
		"hooks_file": ".aider.conf.yml",
		"bins": ("aider",),
		"dirs": ("~/.aider",),
		"envs": ("AIDER_SESSION_ID",),
		"subagent_cli": "aider --message",
	},
	"copilot": {
		"label": "GitHub Copilot CLI",
		"hooks_file": ".github/hooks/session-master.json",
		"bins": ("copilot",),
		"dirs": ("~/.copilot", "~/.config/gh-copilot"),
		"envs": ("COPILOT_SESSION_ID", "GITHUB_COPILOT_SESSION_ID"),
		"subagent_cli": "copilot -p",
	},
	"kiro": {
		"label": "Kiro / Amazon Q",
		"hooks_file": ".kiro/hooks/",
		"bins": ("kiro", "kiro-cli"),	# no bare "q": any executable of that name would mark Kiro available (detect_provider_cmd checks `q chat|agent|translate`)
		"dirs": ("~/.kiro", "~/.aws/amazonq"),
		"envs": ("KIRO_SESSION_ID", "AMAZON_Q_SESSION_ID"),
	},
	"ollama": {
		"label": "Ollama / Local",
		"hooks_file": "OpenAI-compatible local endpoint",
		"bins": ("ollama", "llama-server", "lms"),
		"dirs": ("~/.ollama",),
		"envs": ("OLLAMA_HOST", "OLLAMA_MODELS"),
		"subagent_cli": "ollama run",
	},
}

LOCAL_PROVIDERS = ("ollama",)


def _norm_local_model(name):
	"""Return NAME lower-cased and stripped, without a trailing ':latest' (the form Ollama model names are compared in)."""
	s =str(name or "").strip().lower()
	if s.endswith(":latest"):
		s = s[:-7]
	return s


def ollama_model_installed(model_name, installed_models):
	"""Return True if MODEL_NAME matches any name in INSTALLED_MODELS (treating :latest as optional)."""
	target = _norm_local_model(model_name)
	if not target:
		return False
	for m in (installed_models or ()):
		if _norm_local_model(m) == target:
			return True
	return False


def detect_ollama_models(timeout=0.5):
	"""Best-effort list of locally installed Ollama model names (empty list if Ollama is not running).

	Honors SESSION_MASTER_OLLAMA_MODELS (comma-separated, empty string = none) for deterministic tests.
	"""
	status, models = probe_ollama_models(timeout=timeout)
	return models


def ollama_host_setting():
	"""Return the Ollama host the kit should talk to, or None for the local default.

	Order: SESSION_MASTER_OLLAMA_HOST, then "ollama_host" in the project configuration (session-master-config.json; the project is
	env_project_dir() or the folder above the kit folder), then OLLAMA_HOST. The configuration comes before OLLAMA_HOST because that
	variable often holds a local server's bind address (0.0.0.0) rather than the host to query.
	"""
	v = (os.environ.get("SESSION_MASTER_OLLAMA_HOST") or "").strip()
	if v:
		return v
	project = env_project_dir() or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	try:
		c = load_config(project).get("ollama_host")
	except Exception:
		c = None
	if isinstance(c, str) and c.strip():
		return c.strip()
	return (os.environ.get("OLLAMA_HOST") or "").strip() or None


def ollama_base_url(value=None):
	"""Client URL of the Ollama server: VALUE, else ollama_host_setting(), else http://127.0.0.1:11434.

	The scheme defaults to http and the port to 11434 (Ollama's own default when the value has no port, e.g. the bind value
	0.0.0.0); the wildcard bind addresses 0.0.0.0 / [::] are reached via the loopback address.
	"""
	host = (ollama_host_setting() if value is None else value) or "http://127.0.0.1:11434"
	host = host.strip().rstrip("/")
	scheme = "http"
	if "://" in host:
		scheme, host = host.split("://", 1)
	hostport, _, path = host.partition("/")
	if hostport.startswith("["):	# IPv6 literal
		h, _, rest = hostport[1:].partition("]")
		port = rest[1:] if rest.startswith(":") else ""
		h = "[" + ("::1" if h in ("::", "") else h) + "]"
	else:
		h, _, port = hostport.partition(":")
		h = "127.0.0.1" if h in ("0.0.0.0", "") else h
	port = port or ("443" if scheme == "https" else "11434")
	return "%s://%s:%s%s" % (scheme, h, port, ("/" + path) if path else "")


def probe_ollama_models(timeout=0.5):
	"""Return (status, models): available, empty, or unavailable for the local Ollama metadata endpoint."""
	env_override = os.environ.get("SESSION_MASTER_OLLAMA_MODELS")
	if env_override is not None:
		out = []
		for part in env_override.split(","):
			s = part.strip()
			if s and s not in out:
				out.append(s)
		return ("available" if out else "empty"), out
	url = ollama_base_url() + "/api/tags"
	from urllib.parse import urlsplit
	if _is_loopback_host(urlsplit(url).hostname or ""):
		return _probe_ollama_url(url, timeout)	# a local server answers fast: no cache, a model pulled a second ago shows at once
	now = time.time()
	hit = _OLLAMA_PROBE_CACHE.get(url)
	if hit and now - hit[0] < (OLLAMA_PROBE_TTL if hit[1] != "unavailable" else OLLAMA_PROBE_FAIL_TTL):
		return hit[1], list(hit[2])
	status, models = _probe_ollama_url(url, timeout)
	_OLLAMA_PROBE_CACHE[url] = (now, status, list(models))
	return status, models


OLLAMA_PROBE_TTL = 60.0	# seconds a successful /api/tags answer is reused within one process
OLLAMA_PROBE_FAIL_TTL = 15.0	# seconds an unreachable server is not asked again
_OLLAMA_PROBE_CACHE = {}	# url -> (time, status, models); servers on other hosts only
_RESOLVE_CACHE = {}	# host name -> (time, IPv4 address or None)


def _is_loopback_host(h):
	"""Return True for localhost and loopback literals (127.x, ::1)."""
	h = h.strip("[]").lower()
	return h in ("localhost", "::1") or h.startswith("127.")


def resolve_url(url, ipv4_only=False):
	"""Return (URL with its host NAME replaced by an address, original Host header value or None).

	A name lookup over all address families waits for an IPv6 answer first; for mDNS names (host.local) that answer often never
	comes, and each new connection then takes about 5 s. The lookup here asks for IPv4 (AF_INET) first and falls back to
	AF_UNSPEC (an IPv6 address is bracketed in the URL) when the name has no IPv4 address; the address is cached per process for
	10 minutes. The caller sends the returned Host header value so virtual hosts keep working. With IPV4_ONLY the AF_UNSPEC
	fallback is skipped and an unresolvable name raises OSError. Literals, loopback names and https URLs (the certificate is checked
	against the name) come back unchanged with None.
	"""
	import socket
	from urllib.parse import urlsplit, urlunsplit
	parts = urlsplit(url)
	host = parts.hostname or ""
	if not host or _is_loopback_host(host) or re.match(r"^[0-9.]+$", host) or ":" in host or parts.scheme == "https":
		return url, None
	key = host + ("|ipv4" if ipv4_only else "")
	hit = _RESOLVE_CACHE.get(key)
	if hit and time.time() - hit[0] < 600:
		addr = hit[1]
	else:
		port = parts.port or 80
		addr = None
		try:
			addr = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
		except Exception:
			if not ipv4_only:
				try:
					addr = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)[0][4][0]
				except Exception:
					addr = None
		_RESOLVE_CACHE[key] = (time.time(), addr)
	if not addr:
		if ipv4_only:
			raise OSError("no IPv4 address for %s" % host)
		return url, None
	netloc = ("[%s]" % addr if ":" in addr else addr) + (":%d" % parts.port if parts.port else "")
	return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)), host + (":%d" % parts.port if parts.port else "")


def _ipv4_url(url, ipv4_only=False):
	"""Return only the URL of resolve_url(url, ipv4_only): the host name replaced by its address (see there)."""
	return resolve_url(url, ipv4_only)[0]


def ollama_ipv4_only(config=None):
	"""Return True when the configuration says "helper_llm": {"ipv4_only": true} (resolve Ollama host names over AF_INET only)."""
	try:
		if config is None:
			config = load_config(env_project_dir() or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
		raw = config.get("helper_llm") if isinstance(config, dict) else None
		return bool(isinstance(raw, dict) and raw.get("ipv4_only") is True)
	except Exception:
		return False


def _probe_ollama_url(url, timeout):
	"""Ask one Ollama server for /api/tags; return (status, models) like probe_ollama_models().

	Loopback servers get at most 2 s. A server elsewhere on the network (e.g. another machine running Ollama) gets at least 3 s
	and at most 10 s, because a sleeping or busy host answers slower; the result is cached by probe_ollama_models().
	"""
	from urllib.parse import urlsplit
	try:
		import urllib.request
		host = urlsplit(url).hostname or ""
		host_header = None
		if _is_loopback_host(host):
			timeout = max(0.05, min(float(timeout), 2.0))
		else:
			timeout = max(3.0, min(float(timeout), 10.0))
			url, host_header = resolve_url(url, ollama_ipv4_only())
		req = urllib.request.Request(url, method="GET", headers={"Host": host_header} if host_header else {})
		with urllib.request.urlopen(req, timeout=timeout) as resp:
			if resp.status != 200:
				return "unavailable", []
			data = json.loads(resp.read().decode("utf-8", errors="replace"))
		models = data.get("models") if isinstance(data, dict) else None
		if not isinstance(models, list):
			return "unavailable", []
		out = []
		for item in models:
			if not isinstance(item, dict):
				return "unavailable", []
			nm = item.get("name") or item.get("model")
			if not isinstance(nm, str) or not nm.strip():
				return "unavailable", []
			nm = nm.strip()
			if nm not in out:
				out.append(nm)
		return ("available" if out else "empty"), out
	except Exception:
		return "unavailable", []

DEFAULT_MODEL_TIERS = {
	"claude": {"top": "opus", "mid": "sonnet", "light": "haiku", "deep": "fable"},
	"gemini": {"top": "pro", "mid": "flash", "light": "flash_lite", "deep": "pro-high"},
	"gpt": {"top": "gpt-6.2-astra", "mid": "gpt-5-mini", "light": "gpt-5-nano", "deep": "o3"},
	"cursor": {"top": "claude-4-sonnet", "mid": "cursor-fast", "light": "cursor-small", "deep": "claude-4-opus"},
	"windsurf": {"top": "swe-1", "mid": "swe-1-lite", "light": "swe-1-mini", "deep": "claude-4-opus"},
	"cline": {"top": "claude-sonnet-4", "mid": "deepseek-chat", "light": "claude-haiku-4", "deep": "claude-opus-4"},
	"opencode": {"top": "claude-sonnet-4", "mid": "gpt-5-mini", "light": "gemini-2.5-flash", "deep": "o3"},
	"aider": {"top": "sonnet", "mid": "deepseek-chat", "light": "gpt-5-mini", "deep": "opus"},
	"copilot": {"top": "claude-sonnet-4", "mid": "gpt-5", "light": "gpt-5-mini", "deep": "claude-opus-4"},
	"kiro": {"top": "claude-sonnet-4", "mid": "claude-sonnet-4", "light": "claude-haiku-4", "deep": "claude-opus-4"},
	"ollama": {"top": "qwen2.5-coder:32b", "mid": "qwen2.5-coder:14b", "light": "qwen2.5-coder:7b", "deep": "deepseek-r1:32b"},
}

# Approximate USD per 1M tokens (input, cache_read, cache_creation, output). Override via config "pricing".
DEFAULT_PRICING = {
	"opus": (15.0, 1.5, 18.75, 75.0),
	"fable": (15.0, 1.5, 18.75, 75.0),	# default deep tier of the claude provider; priced like the top tier unless config "pricing" says otherwise
	"sonnet": (3.0, 0.3, 3.75, 15.0),
	"haiku": (0.8, 0.08, 1.0, 4.0),
	"gemini-4": (2.5, 0.25, 2.5, 15.0),
	"gemini-2.5-pro": (1.25, 0.31, 1.25, 10.0),
	"gemini-2.5-flash": (0.15, 0.0375, 0.15, 0.6),
	"flash-lite": (0.075, 0.019, 0.075, 0.3),
	"flash": (0.3, 0.075, 0.3, 1.2),
	"pro": (2.5, 0.25, 2.5, 15.0),
	"gpt-6": (1.25, 0.125, 1.25, 10.0),
	"gpt-5-mini": (0.25, 0.025, 0.25, 2.0),
	"gpt-5-nano": (0.05, 0.005, 0.05, 0.4),
	"gpt-5": (1.25, 0.125, 1.25, 10.0),
	"gpt-4o": (2.5, 1.25, 2.5, 10.0),
	"codex": (1.25, 0.125, 1.25, 10.0),
	"gpt": (1.25, 0.125, 1.25, 10.0),
	"o3": (2.0, 0.5, 2.0, 8.0),
	"deepseek-chat": (0.27, 0.07, 0.27, 1.1),
	"deepseek-r1": (0.55, 0.14, 0.55, 2.19),
	"swe-1": (1.5, 0.15, 1.5, 6.0),
	"qwen": (0.0, 0.0, 0.0, 0.0),
	"llama": (0.0, 0.0, 0.0, 0.0),
	"ollama": (0.0, 0.0, 0.0, 0.0),
}

# Canonical tool-name mapping across providers -> Claude-style canonical names used by hooks & activity rules
_TOOL_ALIASES = {
	# Antigravity (Gemini)
	"run_command": "Bash",
	"edit_file": "Edit",
	"write_file": "Write",
	"read_file": "Read",
	"invoke_subagent": "Agent",
	"send_message": "SendMessage",
	"search_web": "WebSearch",
	"manage_task": "TaskOutput",
	"manage_subagents": "TaskOutput",
	# Gemini CLI
	"run_shell_command": "Bash",
	"replace": "Edit",
	"read_many_files": "Read",
	"google_web_search": "WebSearch",
	"web_fetch": "WebFetch",
	"search_file_content": "Grep",
	"list_directory": "Glob",
	# OpenAI Codex / GPT
	"shell": "Bash",
	"local_shell": "Bash",
	"exec_command": "Bash",
	"apply_patch": "Edit",
	"spawn_agent": "Agent",
	# Cursor / Windsurf / Cascade
	"run_terminal_cmd": "Bash",
	"beforeShellExecution": "Bash",
	"pre_run_command": "Bash",
	"pre_write_code": "Edit",
	"post_write_code": "Edit",
	"afterFileEdit": "Edit",
	"beforeReadFile": "Read",
	# Cline / Roo Code
	"execute_command": "Bash",
	"replace_in_file": "Edit",
	"write_to_file": "Write",
	"new_task": "Agent",
	"search_files": "Grep",
	# OpenCode / Copilot / Kiro
	"bash": "Bash",
	"edit": "Edit",
	"write": "Write",
	"create": "Write",
	"read": "Read",
	"view": "Read",
	"glob": "Glob",
	"grep": "Grep",
	"task": "Agent",
	"execute_bash": "Bash",
	"fs_write": "Write",
	"fs_read": "Read",
}


def opencode_selected_model():
	"""Only read recent model metadata, never attribute another project's sessions or tokens."""
	import sqlite3
	from contextlib import closing
	from pathlib import Path
	base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
	db = base / "opencode/opencode.db"
	try:
		if not db.is_file():
			return ""
		with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as conn:
			# OpenCode stores timestamps in milliseconds. Ignore stale and archived selections.
			row = conn.execute("SELECT model FROM session_v2 WHERE time_archived IS NULL AND model IS NOT NULL "
			                   "AND time_updated >= ? ORDER BY time_updated DESC LIMIT 1", (int((time.time()-30*86400)*1000),)).fetchone()
		data = json.loads(row[0]) if row else {}
		if not isinstance(data, dict):
			return ""
		pid, model = data.get("providerID"), data.get("id")
		if all(isinstance(v, str) and re.fullmatch(r"[\w./:@+_-]{1,160}", v) for v in (pid, model)):
			return pid + "/" + model
	except (OSError, sqlite3.Error, ValueError, TypeError):
		pass
	return ""


def detect_provider_available(provider):
	"""Best-effort local availability check for any provider in PROVIDERS."""
	meta = PROVIDER_METADATA.get(provider)
	if not meta:
		return False
	for b in meta.get("bins") or ():
		if shutil.which(os.path.expanduser(b)):
			return True
	for d in meta.get("dirs") or ():
		if os.path.isdir(os.path.expanduser(d)):
			return True
	return False

DEFAULT_EXEMPT_AGENT_TYPES = (
	# Claude Code
	"web-fetch", "claude-code-guide", "statusline-setup", "Explore",
	# Antigravity / Gemini
	"research", "browser", "image-generator",
	# Codex / GPT
	"explorer", "read-only",
)


# ---- Environment helpers (neutral aliases + full Claude backward compatibility) ----

def env_project_dir():
	"""Return the absolute project folder named by SESSION_MASTER_PROJECT_DIR (or the provider-specific variable), or None."""
	for k in ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR"):
		v = os.environ.get(k)
		if v:
			return os.path.abspath(v)
	return None


def env_state_dir():
	"""Return the absolute state folder named by SESSION_MASTER_DIR (or the provider-specific variable), or None."""
	for k in ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR"):
		v = os.environ.get(k)
		if v:
			return os.path.abspath(os.path.expanduser(v))
	return None


def project_dir(kit_dir):
	"""Return the project folder of a kit installed in KIT_DIR: the folder above `session-master-kit/`, else $SESSION_MASTER_PROJECT_DIR, else the cwd."""
	if os.path.basename(kit_dir) == "session-master-kit":
		return os.path.dirname(kit_dir)
	return env_project_dir() or os.getcwd()


def state_dir(project, config=None):
	"""Return the state folder of PROJECT: the environment override, else config "state_dir" (relative to the project), else ~/.cache/claude-master/<project folder name>."""
	env = env_state_dir()
	if env:
		return env
	cfg_dir = (config or {}).get("state_dir")
	if cfg_dir:
		return os.path.normpath(os.path.join(project, os.path.expanduser(str(cfg_dir))))
	return os.path.expanduser("~/.cache/claude-master/" + os.path.basename(os.path.abspath(project).rstrip("/\\")))


def safe_int(value, default):
	"""Return int(VALUE), or DEFAULT when VALUE is missing or not a number (configuration and environment values must never crash a hook)."""
	try:
		return int(value) if value not in (None, "") else default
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
	return p == f or p.startswith(f.rstrip("/\\") + os.sep)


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


def config_paths(project, kit_dir=None):
	"""Return the configuration files that exist, in load order: <project>/.claude/ (older location), then the kit folder."""
	kit_dir = kit_dir or os.path.join(project, "session-master-kit")
	return [p for p in (config_file(os.path.join(project, ".claude")), config_file(kit_dir)) if p]


def load_config(project, kit_dir=None):
	"""Return the merged configuration dict (keys of the kit folder's file replace those of .claude/); unreadable files are skipped."""
	cfg = {}
	for p in config_paths(project, kit_dir):
		try:
			d = json5_load(p)
		except Exception:
			continue
		if isinstance(d, dict):
			cfg.update(d)
	return cfg


def env_session_pid():
	"""Return the session process id given by SESSION_MASTER_PID (or a provider-specific variable) as an int, or None."""
	for k in ("SESSION_MASTER_PID", "CLAUDE_SESSION_PID", "GEMINI_SESSION_PID", "CODEX_SESSION_PID", "OPENAI_SESSION_PID"):
		v = os.environ.get(k, "")
		if v.isdigit():
			return int(v)
	return None


def env_provider_hint():
	"""Return the provider id implied by the environment (SESSION_MASTER_PROVIDER first, then provider-specific session variables), or None."""
	p =(os.environ.get("SESSION_MASTER_PROVIDER") or "").strip().lower()
	if p in PROVIDERS:
		return p
	if os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDE_SESSION_PID"):
		return "claude"
	if os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or os.environ.get("GEMINI_SESSION_ID") or os.environ.get("GEMINI_SESSION_PID"):
		return "gemini"
	if os.environ.get("CODEX_SESSION_ID") or os.environ.get("OPENAI_SESSION_ID") or os.environ.get("CODEX_SESSION_PID"):
		return "gpt"
	if os.environ.get("CURSOR_SESSION_ID") or os.environ.get("CURSOR_TRACE_ID"):
		return "cursor"
	if os.environ.get("WINDSURF_SESSION_ID") or os.environ.get("CASCADE_SESSION_ID"):
		return "windsurf"
	if os.environ.get("CLINE_TASK_ID") or os.environ.get("ROO_TASK_ID"):
		return "cline"
	if os.environ.get("OPENCODE_SESSION_ID"):
		return "opencode"
	if os.environ.get("AIDER_SESSION_ID"):
		return "aider"
	if os.environ.get("COPILOT_SESSION_ID") or os.environ.get("GITHUB_COPILOT_SESSION_ID"):
		return "copilot"
	if os.environ.get("KIRO_SESSION_ID") or os.environ.get("AMAZON_Q_SESSION_ID"):
		return "kiro"
	if os.environ.get("OLLAMA_SESSION_ID"):
		return "ollama"
	return None


def session_title(pid, provider=None):
	"""Return the title the host application shows for the session with process PID (Claude Code: the "name" of ~/.claude/sessions/PID.json), or "" when unknown.

	$SESSION_MASTER_CLAUDE_SESSIONS_DIR overrides the folder. Other providers expose no session file the kit can read."""
	if provider not in (None, "claude") or not pid:
		return ""
	folder = os.environ.get("SESSION_MASTER_CLAUDE_SESSIONS_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "sessions")
	try:
		with open(os.path.join(folder, "%s.json" % pid), encoding="utf-8") as f:
			data = json.load(f)
		return str(data.get("name") or "").strip() if isinstance(data, dict) else ""
	except (OSError, ValueError):
		return ""


def env_session_ids(pid, provider=None):
	"""Return session metadata dict (provider, session_id, socket) from environment."""
	out = {}
	if provider:
		out["provider"] = provider
	sid = (os.environ.get("SESSION_MASTER_SESSION_ID")
	       or os.environ.get("CLAUDE_CODE_SESSION_ID")
	       or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
	       or os.environ.get("GEMINI_SESSION_ID")
	       or os.environ.get("CODEX_SESSION_ID")
	       or os.environ.get("OPENAI_SESSION_ID")
	       or os.environ.get("CURSOR_SESSION_ID")
	       or os.environ.get("WINDSURF_SESSION_ID")
	       or os.environ.get("CASCADE_SESSION_ID")
	       or os.environ.get("CLINE_TASK_ID")
	       or os.environ.get("ROO_TASK_ID")
	       or os.environ.get("OPENCODE_SESSION_ID")
	       or os.environ.get("AIDER_SESSION_ID")
	       or os.environ.get("COPILOT_SESSION_ID")
	       or os.environ.get("GITHUB_COPILOT_SESSION_ID")
	       or os.environ.get("KIRO_SESSION_ID")
	       or os.environ.get("AMAZON_Q_SESSION_ID")
	       or os.environ.get("OLLAMA_SESSION_ID")
	       or "")
	if sid:
		out["session_id"] = sid
	sock = os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET", "")
	if sock and pid and str(pid) in os.path.basename(sock):
		out["socket"] = sock
	return out


# ---- Process & Session Detection ----

def _cmd_tokens(cmd, win=None):
	"""Split the command line CMD into tokens (quote-aware on Windows, whitespace split elsewhere)."""
	if win is None:
		win = sys.platform.startswith("win")
	if win:
		return [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', cmd or "")]
	return (cmd or "").split()


def _exe_name(cmd, win=None):
	"""Return the executable base name of CMD (lower-cased and without `.exe` on Windows), or ''."""
	if win is None:
		win = sys.platform.startswith("win")
	toks = _cmd_tokens(cmd, win=win)
	if not toks:
		return ""
	if not win:
		return os.path.basename(toks[0])
	n = re.split(r"[\\/]", toks[0])[-1].lower()
	return n[:-4] if n.endswith(".exe") else n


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
	name = re.split(r"[\\/]", script)[-1]
	return name.rsplit(".", 1)[0] if "." in name else name


def detect_provider_cmd(cmd, win=None):
	"""Identify which AI coding agent CLI/hub owns CMD -> provider id (an entry of PROVIDERS) or None.

	An interpreter (node, bun, python) counts only when the script it RUNS (its first non-option argument, or the module
	after `-m`) names the agent; later arguments and other path components do not match.
	"""
	if not cmd:
		return None
	n = _exe_name(cmd, win=win)
	toks = _cmd_tokens(cmd, win=win)
	script = _script_arg(toks)
	tail = [script] if script else []
	stem = _script_stem(script).lower() if script else ""

	# Claude Code
	if n == "claude":
		return "claude"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/]claude-code[\\/]|[\\/]claude[\\/.]|[\\/]claude$", t) for t in tail):
			return "claude"

	# Gemini / Antigravity (agy CLI/hub, gemini CLI)
	if n in ("agy", "gemini", "antigravity"):
		return "gemini"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/](@google[\\/])?gemini-cli[\\/]|[\\/]gemini(\.js|\.mjs)?$|[\\/]antigravity([\\/]|$)", t) for t in tail):
			return "gemini"
	if n in ("python", "python3") and stem in ("gemini", "gemini-cli", "antigravity", "agy"):
		return "gemini"

	# GPT / OpenAI Codex CLI
	if n in ("codex", "codex-cli"):
		return "gpt"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/](@openai[\\/])?codex([\\/.]|$)", t) for t in tail):
			return "gpt"
	if n in ("python", "python3") and stem in ("codex", "codex-cli"):
		return "gpt"

	# Cursor Agent / CLI
	if n in ("cursor-agent", "cursor"):
		return "cursor"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/]cursor-agent([\\/.]|$)", t) for t in tail):
			return "cursor"

	# Windsurf / Cascade
	if n in ("windsurf", "cascade"):
		return "windsurf"

	# Cline / Roo Code
	if n in ("cline", "roo", "roo-code"):
		return "cline"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/](cline|roo-code)([\\/.]|$)", t) for t in tail):
			return "cline"

	# OpenCode
	if n.lower() in ("opencode", "opencode.cmd", "opencode.exe", "opencode-cli"):
		return "opencode"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/]opencode(?:-ai)?([\\/.]|$)", t) for t in tail):
			return "opencode"

	# Aider
	if n == "aider":
		return "aider"
	if n in ("python", "python3"):
		if stem == "aider":
			return "aider"

	# GitHub Copilot CLI
	if n == "copilot":
		return "copilot"
	if n == "gh" and tail and tail[0] == "copilot":
		return "copilot"
	if n in ("node", "bun"):
		if any(re.search(r"[\\/](@github[\\/])?copilot([\\/.]|$)", t) for t in tail):
			return "copilot"

	# Kiro / Amazon Q CLI
	if n in ("kiro", "kiro-cli"):
		return "kiro"
	if n == "q" and tail and tail[0] in ("chat", "agent", "translate"):
		return "kiro"

	# Ollama / Local OpenAI-compatible server/CLI
	if n in ("ollama", "llama-server", "lms"):
		return "ollama"

	return None


def is_agent_session_cmd(cmd, win=None):
	"""True when CMD is the command line of a supported coding-agent session (see detect_provider_cmd)."""
	return detect_provider_cmd(cmd, win=win) is not None


def cmd_mentions_repo(cmd, repo):
	"""True when CMD explicitly targets REPO (e.g. Antigravity's --add-dir=<repo> or workspace path)."""
	if not cmd or not repo:
		return False
	norm_repo = os.path.normcase(os.path.normpath(repo))
	norm_cmd = os.path.normcase(cmd)
	return norm_repo in norm_cmd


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


KNOWN_PROVIDER_MODELS = {
	"claude": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"],
	"gemini": ["gemini-4-neon-high", "gemini-4-neon-xhigh", "gemini-3.5-flash-lite"],
}


def known_models(provider, config=None):
	"""Models known for PROVIDER without a live listing: config "provider_models"[PROVIDER] when it is a list, else the built-in KNOWN_PROVIDER_MODELS."""
	cfg = ((config or {}).get("provider_models") or {}).get(provider) if isinstance((config or {}).get("provider_models"), dict) else None
	if isinstance(cfg, list):
		return [str(m).strip() for m in cfg if str(m or "").strip()]
	return list(KNOWN_PROVIDER_MODELS.get(provider, []))


def model_tiers(config=None, settings=None):
	"""Merge partial overrides tier-by-tier. Dashboard choices take precedence over project defaults."""
	tiers = {p: dict(v) for p, v in DEFAULT_MODEL_TIERS.items()}
	for source in (config, settings):
		overrides = source.get("model_tiers") if isinstance(source, dict) else None
		for pid, mapping in (overrides.items() if isinstance(overrides, dict) else ()):
			if pid in tiers and isinstance(mapping, dict):
				for key, name in mapping.items():
					if key in tiers[pid] and isinstance(name, str) and name.strip():
						tiers[pid][key] = name.strip()
	return tiers


def resolve_model_tier(model, provider=None, config=None, settings=None):
	"""Use mid for normal agent work and pass explicit model names through."""
	prov = (provider or env_provider_hint() or "claude").lower()
	model = (model or "mid").strip() or "mid"
	return model_tiers(config, settings).get(prov, {}).get(model.lower(), model)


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
	if "opus" in name or "fable" in name:
		return "deep" if "fable" in name else "top"
	return None


# ---- Hook Wire-Protocol Adapter (Claude Code, Antigravity, Gemini CLI, Codex/GPT) ----

def detect_hook_protocol(data):
	"""Detect the caller's hook wire format from its JSON payload -> "claude" (default), "antigravity", "gemini-cli", "cursor", "windsurf", "copilot" or "codex"."""
	if not isinstance(data, dict):
		return "claude"
	if "toolCall" in data or "hookEventName" in data or "conversationId" in data or "workspacePaths" in data:
		return "antigravity"
	if data.get("hook_event_name") in ("BeforeTool", "AfterTool", "BeforeAgent", "AfterAgent", "PreCompress"):
		return "gemini-cli"
	if "cursor_version" in data or data.get("hook_event_name") in (
		"beforeShellExecution", "beforeReadFile", "afterFileEdit", "beforeSubmitPrompt", "beforeMCPExecution",
	):
		return "cursor"
	if "agent_action_name" in data:
		return "windsurf"
	if "copilot_version" in data or data.get("hook_event_name") in ("preToolUse", "postToolUse", "sessionStart"):
		return "copilot"
	# 10.8.1: Copilot CLI hook payloads are camelCase ({timestamp, cwd, toolName, toolArgs[, toolResult]}, sessionStart/
	# userPromptSubmitted: {timestamp, cwd, source|prompt}, optional sessionId) and carry no event name or version field.
	if "toolName" in data or "toolArgs" in data or "toolResult" in data or (
		"sessionId" in data and "hook_event_name" not in data and "session_id" not in data
	) or ("timestamp" in data and "cwd" in data and ("initialPrompt" in data or "source" in data or "prompt" in data)
	      and "hook_event_name" not in data and "session_id" not in data):
		return "copilot"
	if "codex_session_id" in data or data.get("provider") == "gpt" or (
		"turn_id" in data and data.get("hook_event_name") in ("PreToolUse", "PostToolUse")
	):
		return "codex"
	return "claude"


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
		return "claude", {}
	proto = detect_hook_protocol(data)
	norm = dict(data)
	norm["_protocol"] = proto

	if proto == "antigravity":
		tc = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
		raw_tool = tc.get("name") or data.get("tool_name") or ""
		raw_args = tc.get("args") if isinstance(tc.get("args"), dict) else (data.get("tool_input") or {})
		canon = canonical_tool_name(raw_tool)
		inp = dict(raw_args)
		if raw_tool == "run_command":
			inp.setdefault("command", raw_args.get("CommandLine") or "")
		elif raw_tool in ("edit_file", "write_file", "read_file"):
			inp.setdefault("file_path", raw_args.get("Path") or "")
		elif raw_tool == "invoke_subagent":
			inp.setdefault("subagent_type", raw_args.get("TypeName") or "")
			inp.setdefault("prompt", raw_args.get("Prompt") or "")
			inp.setdefault("description", raw_args.get("Role") or "")
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		if "transcriptPath" in data:
			norm.setdefault("transcript_path", data.get("transcriptPath"))
		if "conversationId" in data:
			norm.setdefault("session_id", data.get("conversationId"))
		if "lastUserInput" in data:
			norm.setdefault("prompt", data.get("lastUserInput"))
		if "continuationActive" in data:
			norm.setdefault("stop_hook_active", bool(data.get("continuationActive")))
		if "hookEventName" in data:
			norm.setdefault("hook_event_name", data.get("hookEventName"))
		return proto, norm

	if proto == "cursor":
		ev = data.get("hook_event_name") or ""
		raw_tool = data.get("tool_name") or ev
		canon = canonical_tool_name(raw_tool)
		inp = dict(data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {})
		if data.get("command"):
			inp.setdefault("command", data.get("command"))
		if data.get("file_path"):
			inp.setdefault("file_path", data.get("file_path"))
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		if data.get("conversation_id"):
			norm.setdefault("session_id", data.get("conversation_id"))
		if data.get("prompt"):
			norm.setdefault("prompt", data.get("prompt"))
		return proto, norm

	if proto == "windsurf":
		ev = data.get("agent_action_name") or ""
		ti = data.get("tool_info") if isinstance(data.get("tool_info"), dict) else {}
		canon = canonical_tool_name(ev)
		inp = dict(ti)
		if ti.get("command_line"):
			inp.setdefault("command", ti.get("command_line"))
		if ti.get("file_path"):
			inp.setdefault("file_path", ti.get("file_path"))
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = ev
			norm["tool_input"] = inp
		if data.get("trajectory_id"):
			norm.setdefault("session_id", data.get("trajectory_id"))
		return proto, norm

	if proto in ("gemini-cli", "codex", "copilot"):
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
		if proto == "codex" and raw_tool == "spawn_agent":
			inp.setdefault("prompt", raw_inp.get("message") or "")
			inp.setdefault("description", raw_inp.get("task_name") or "")
			inp.setdefault("subagent_type", raw_inp.get("agent_type") or "")
		elif raw_tool in ("run_shell_command", "shell", "local_shell", "exec_command", "bash", "execute_bash", "execute_command"):
			inp.setdefault("command", raw_inp.get("command") or raw_inp.get("cmd") or "")
		elif raw_tool in ("replace", "write_file", "read_file", "apply_patch", "edit", "write", "create", "read", "view", "fs_write", "fs_read"):
			inp.setdefault("file_path", raw_inp.get("file_path") or raw_inp.get("path") or raw_inp.get("file") or "")
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		if proto == "copilot":	# 10.8.1: camelCase payload fields -> the Claude-style keys the hooks read
			if data.get("sessionId") and not data.get("session_id"):
				norm["session_id"] = data.get("sessionId")
			if "toolResult" in data and "tool_response" not in data:
				norm["tool_response"] = data.get("toolResult")
			if data.get("initialPrompt") and not data.get("prompt"):
				norm["prompt"] = data.get("initialPrompt")
		return proto, norm

	return proto, norm


def emit_pre_tool_result(protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
	"""Write PreToolUse response in PROTOCOL's native format and return process exit code."""
	if protocol == "antigravity":
		if denied_reason:
			print(json.dumps({"decision": "deny", "reason": denied_reason}))
		else:
			decision = default_decision if default_decision in ("allow", "ask", "force_ask") else "allow"
			out = {"decision": decision}
			if allow_reason:
				out["reason"] = allow_reason
			print(json.dumps(out))
		return 0
	if protocol == "gemini-cli":
		if denied_reason:
			print(json.dumps({"decision": "deny", "reason": denied_reason}))
		else:
			print(json.dumps({"decision": "allow"}))
		return 0
	if protocol == "cursor":
		if denied_reason:
			print(json.dumps({"permission": "deny", "userMessage": denied_reason, "agentMessage": denied_reason}))
		else:
			print(json.dumps({"permission": "allow"}))
		return 0
	if protocol == "copilot":
		if denied_reason:
			print(json.dumps({"permissionDecision": "deny", "permissionDecisionReason": denied_reason}))
		else:
			print(json.dumps({"permissionDecision": "allow"}))
		return 0
	# Claude Code, Codex, Windsurf, Kiro, OpenCode default
	if denied_reason:
		sys.stderr.write(denied_reason.rstrip("\n") + "\n")
		return 2
	if allow_reason:
		print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
		                                         "permissionDecisionReason": allow_reason}}))
	return 0


def emit_post_tool_noop(protocol):
	"""Answer a PostToolUse hook that has nothing to say: `{}` for Antigravity, no output elsewhere. Returns the exit code 0."""
	if protocol == "antigravity":
		print("{}")
	return 0


def emit_context_injection(protocol, event_name, text):
	"""Emit injected context for SessionStart / UserPromptSubmit / PreInvocation / PostToolUse."""
	if not text:
		if protocol == "antigravity":
			print("{}")
		return 0
	if protocol == "antigravity":
		print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}))
		return 0
	print(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}))
	return 0


NUDGE_TTL_SECONDS = 2 * 3600	# T80: a queued nudge older than this is dropped (a stale command must not fire in a later, unrelated session)


class file_lock:
	"""Exclusive lock on `<path>.lock` for a read-modify-write of the shared file PATH (fcntl; msvcrt on Windows; best effort, never raises)."""

	def __init__(self, path):
		"""Remember the lock file name for PATH."""
		self.path = path + ".lock"
		self.f = None

	def __enter__(self):
		"""Open the lock file and wait for the exclusive lock (up to ~2 s on Windows)."""
		try:
			os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
			self.f = open(self.path, "a+")
			if os.name == "nt":
				import msvcrt
				for _ in range(100):
					try:
						self.f.seek(0)
						msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
						break
					except OSError:
						time.sleep(0.02)
			else:
				import fcntl
				fcntl.flock(self.f, fcntl.LOCK_EX)
		except Exception:
			pass
		return self

	def __exit__(self, *exc):
		"""Close the lock file, which releases the lock."""
		try:
			if self.f:
				self.f.close()
		except Exception:
			pass


class _nudge_lock(file_lock):
	"""Lock around the read-modify-write of pending-nudges.json in STATE_DIR."""

	def __init__(self, state_dir):
		"""Lock `<state_dir>/pending-nudges.json`."""
		file_lock.__init__(self, os.path.join(state_dir, "pending-nudges.json"))


def locked_json_update(path, update, default=None):
	"""Read the JSON file PATH (DEFAULT, or {}, when missing or corrupt), call UPDATE(state), write the result atomically; returns the new state.

	UPDATE may mutate the state in place and return None, or return a replacement. The whole step runs under file_lock(PATH), so
	parallel hooks do not lose each other's updates; a read-only state folder leaves the file untouched and still returns the state.
	"""
	with file_lock(path):
		try:
			with open(path, encoding="utf-8") as f:
				state = json.load(f)
		except (OSError, ValueError):
			state = None
		if state is None:
			state = {} if default is None else default
		result = update(state)
		if result is not None:
			state = result
		try:
			write_atomic(path, json.dumps(state), fsync=False)
		except OSError:
			pass
		return state


def _nudge_text(x):
	"""Entry -> message; old plain-string entries and new {"ts", "msg"} entries are both readable."""
	return x.get("msg") if isinstance(x, dict) else x


def _nudge_fresh(x, now, ttl):
	"""Plain strings (no timestamp) are kept; entries older than TTL are dropped."""
	return not isinstance(x, dict) or (isinstance(x.get("ts"), (int, float)) and now - x["ts"] <= ttl)


def _nudge_write(nf, st):
	"""Write the pending-nudges dictionary `st` to the file `nf` atomically."""
	write_atomic(nf, json.dumps(st), fsync=False)


def queue_antigravity_nudge(state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
	"""Queue a short PostToolUse nudge for Antigravity to inject on the next PreInvocation (entries expire after TTL seconds, default 2 h)."""
	if not state_dir or not msg:
		return
	sid = str(session_id or "default")
	nf = os.path.join(state_dir, "pending-nudges.json")
	now = time.time() if now is None else now
	ttl = NUDGE_TTL_SECONDS if ttl is None else ttl
	with _nudge_lock(state_dir):
		try:
			with open(nf, encoding="utf-8") as f:
				st = json.load(f)
			if not isinstance(st, dict):
				st = {}
		except Exception:
			st = {}
		items = st.get(sid)
		if not isinstance(items, list):
			items = []
		items = [x for x in items if _nudge_fresh(x, now, ttl)]
		if msg not in [_nudge_text(x) for x in items]:
			items.append({"ts": now, "msg": msg})
		st[sid] = items[-max_per_session:]
		if len(st) > 25:
			for old_k in list(st.keys())[:-25]:
				st.pop(old_k, None)
		try:
			os.makedirs(state_dir, exist_ok=True)
			_nudge_write(nf, st)
		except Exception:
			pass


def pop_antigravity_nudges(state_dir, session_id, ttl=None, now=None):
	"""Pop and return any queued PostToolUse nudges for SESSION_ID (list of strings); nudges older than TTL (default 2 h) are dropped."""
	if not state_dir:
		return []
	sid = str(session_id or "default")
	nf = os.path.join(state_dir, "pending-nudges.json")
	now = time.time() if now is None else now
	ttl = NUDGE_TTL_SECONDS if ttl is None else ttl
	with _nudge_lock(state_dir):
		try:
			with open(nf, encoding="utf-8") as f:
				st = json.load(f)
			if not isinstance(st, dict) or sid not in st:
				return []
			items = st.pop(sid, [])
			_nudge_write(nf, st)
			if not isinstance(items, list):
				return []
			return [str(_nudge_text(x)) for x in items if x and _nudge_fresh(x, now, ttl) and _nudge_text(x)]
		except Exception:
			return []


def emit_stop_reminder(protocol, text, block=False):
	"""Emit a Stop-hook reminder TEXT in the protocol's native format (a blocking reply when BLOCK). Returns the exit code 0."""
	if not text:
		if protocol == "antigravity":
			print("{}")
		return 0
	if protocol == "antigravity":
		print(json.dumps({"decision": "continue", "reason": text}))
		return 0
	if block:
		print(json.dumps({"decision": "block", "reason": text, "systemMessage": text}))
		return 0
	print(json.dumps({"systemMessage": text}))
	return 0


# ---- Multi-Provider Transcript Discovery & Normalization ----

def _claude_projects_dir(project_dir):
	"""Return the folder where Claude Code keeps the transcripts of PROJECT_DIR (every non-alphanumeric character of the path becomes '-')."""
	return os.environ.get("CLAUDE_TRANSCRIPTS_DIR") or os.path.join(
		os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"),
		"projects", re.sub(r"[^A-Za-z0-9]", "-", project_dir))


claude_projects_dir = _claude_projects_dir	# public name for other kit modules


def _antigravity_brain_dirs():
	"""Return the Antigravity `brain` folders that hold session transcripts (the environment override, else the existing ones under ~/.gemini)."""
	env = os.environ.get("ANTIGRAVITY_BRAIN_DIR") or os.environ.get("GEMINI_TRANSCRIPTS_DIR")
	if env:
		return [os.path.expanduser(env)]
	home = os.path.expanduser("~")
	out = []
	for sub in ("antigravity", "antigravity-ide", "antigravity-cli"):
		d = os.path.join(home, ".gemini", sub, "brain")
		if os.path.isdir(d):
			out.append(d)
	return out


def _gemini_cli_chat_dirs():
	"""Return the folders that hold Gemini CLI chat files (the environment override, else ~/.gemini/tmp when it exists)."""
	env = os.environ.get("GEMINI_CLI_TRANSCRIPTS_DIR")
	if env:
		return [os.path.expanduser(env)]
	root = os.path.join(os.path.expanduser("~"), ".gemini", "tmp")
	return [root] if os.path.isdir(root) else []


def _codex_sessions_dir():
	"""Return the Codex session folder (the environment override, else ~/.codex/sessions when it exists), or None."""
	env = os.environ.get("CODEX_TRANSCRIPTS_DIR")
	if env:
		return os.path.expanduser(env)
	d = os.path.join(os.path.expanduser("~"), ".codex", "sessions")
	return d if os.path.isdir(d) else None


_PROJ_MENTION_CACHE = {}
_PROJ_MENTION_CACHE_FILE = None
_PROJ_MENTION_CACHE_DIRTY = False


def _project_mention_cache_path(project_dir):
	"""Return the file that caches which transcripts mention PROJECT_DIR (in the state folder), or None when there is no state folder."""
	sd = env_state_dir()
	if sd and os.path.isdir(sd):
		return os.path.join(sd, "session-project-cache.json")
	local_sd = os.path.join(os.path.abspath(project_dir), "session-master-kit", ".state")
	if os.path.isdir(local_sd):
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
	norm_p = os.path.abspath(project_dir).rstrip("/\\")
	_load_project_mention_cache(norm_p)
	try:
		st = os.stat(path)
		sz = st.st_size
		mt = int(st.st_mtime)
	except OSError:
		return False
	ckey = f"v3|{path}|{norm_p}|{head_bytes}"	# 10.8.1: v3 = boundary-aware match (v2 entries matched path prefixes)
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
	              for c in dict.fromkeys((norm_p, norm_p.replace("\\", "/"), json.dumps(norm_p)[1:-1])) if c)
	_PROJ_MENTION_CACHE[ckey] = {"match": matched, "sz": sz, "mt": mt}
	_PROJ_MENTION_CACHE_DIRTY = True
	return matched


def _antigravity_subagent_ids(path):
	"""Find subagent conversationIds launched via invoke_subagent in an Antigravity transcript."""
	found = []
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			text = f.read()
	except OSError:
		return found
	# Look for conversationId values returned after invoke_subagent (handles both raw JSON and JSON-escaped strings)
	for m in re.finditer(r'\\?"conversationId\\?"\s*:\s*\\?"([0-9a-f-]{8,})\\?"', text):
		cid = m.group(1)
		if cid not in found:
			found.append(cid)
	return found


def discover_sessions(project_dir, provider=None):
	"""Discover session transcripts for PROJECT_DIR across providers.

	Returns list of dicts: {provider, sid, main_path, mtime, files: [(path, kind), ...]}.
	"""
	if provider in PROVIDERS:
		wanted = {provider}
	elif os.environ.get("CLAUDE_TRANSCRIPTS_DIR") and not any(
			os.environ.get(k) for k in ("ANTIGRAVITY_BRAIN_DIR", "GEMINI_TRANSCRIPTS_DIR", "GEMINI_CLI_TRANSCRIPTS_DIR", "CODEX_TRANSCRIPTS_DIR")):
		wanted = {"claude"}
	else:
		wanted = set(PROVIDERS)
	sessions = []

	# 1. Claude Code
	if "claude" in wanted:
		cdir = _claude_projects_dir(project_dir)
		if os.path.isdir(cdir):
			for p in glob.glob(os.path.join(cdir, "*.jsonl")):
				sid = os.path.basename(p)[:-6]
				files = [(p, "session")]
				for sp in sorted(glob.glob(os.path.join(cdir, sid, "subagents", "*.jsonl"))):
					kind = "agent"
					meta = sp[:-6] + ".meta.json"
					try:
						mj = json.load(open(meta, encoding="utf-8"))
						kind = "agent:" + (mj.get("description") or "")[:40] + ":" + (mj.get("model") or "")
					except Exception:
						pass
					files.append((sp, kind))
				try:
					mt = os.path.getmtime(p)
				except OSError:
					mt = 0
				sessions.append({"provider": "claude", "sid": sid, "main_path": p, "mtime": mt, "files": files})

	# 2. Antigravity / Gemini
	if "gemini" in wanted:
		subagent_cids = set()
		by_cid = {}
		for bdir in _antigravity_brain_dirs():
			for p in glob.glob(os.path.join(bdir, "*", ".system_generated", "logs", "transcript.jsonl")):
				cid = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(p))))
				by_cid[cid] = p
		# Identify subagent transcripts referenced by parent conversations
		parent_subs = {}
		for cid, p in by_cid.items():
			if not _file_mentions_project(p, project_dir):
				continue
			subs = [s for s in _antigravity_subagent_ids(p) if s != cid and s in by_cid]
			if subs:
				parent_subs[cid] = subs
				subagent_cids.update(subs)
		for cid, p in by_cid.items():
			if cid in subagent_cids:
				continue
			if not _file_mentions_project(p, project_dir):
				continue
			files = [(p, "session")]
			for scid in parent_subs.get(cid, []):
				files.append((by_cid[scid], "agent:" + scid[:8]))
			try:
				mt = os.path.getmtime(p)
			except OSError:
				mt = 0
			sessions.append({"provider": "gemini", "sid": cid, "main_path": p, "mtime": mt, "files": files})

		# Gemini CLI JSON sessions (~/.gemini/tmp/<hash>/chats/session-*.json)
		proj_hash = hashlib.sha256(os.path.abspath(project_dir).encode("utf-8")).hexdigest()
		for gdir in _gemini_cli_chat_dirs():
			for p in glob.glob(os.path.join(gdir, "*", "chats", "session-*.json")):
				parent_hash = os.path.basename(os.path.dirname(os.path.dirname(p)))
				if parent_hash != proj_hash and not _file_mentions_project(p, project_dir):
					continue
				sid = os.path.splitext(os.path.basename(p))[0]
				try:
					mt = os.path.getmtime(p)
				except OSError:
					mt = 0
				sessions.append({"provider": "gemini", "sid": sid, "main_path": p, "mtime": mt, "files": [(p, "session")]})

	# 3. OpenAI Codex / GPT
	if "gpt" in wanted:
		xdir = _codex_sessions_dir()
		if xdir:
			for p in glob.glob(os.path.join(xdir, "**", "*.jsonl"), recursive=True):
				if not _file_mentions_project(p, project_dir, head_bytes=32768):
					continue
				sid = os.path.splitext(os.path.basename(p))[0]
				try:
					mt = os.path.getmtime(p)
				except OSError:
					mt = 0
				sessions.append({"provider": "gpt", "sid": sid, "main_path": p, "mtime": mt, "files": [(p, "session")]})

	_flush_project_mention_cache()
	sessions.sort(key=lambda s: s["mtime"], reverse=True)
	return sessions


def detect_transcript_format(path):
	"""Sniff transcript file format: 'antigravity' | 'gemini-cli' | 'codex' | 'claude'."""
	if path.endswith(".json"):
		return "gemini-cli"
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
				if "step_index" in r or r.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC"):
					return "antigravity"
				if r.get("type") in ("session_meta", "event_msg", "response_item"):
					return "codex"
				if r.get("type") in ("assistant", "user", "system", "progress", "file-history-snapshot"):
					return "claude"
	except Exception:
		pass
	return "claude"


def provider_of_transcript(path):
	"""Map transcript file format to provider ('claude' | 'gemini' | 'gpt')."""
	fmt = detect_transcript_format(path)
	if fmt in ("antigravity", "gemini-cli"):
		return "gemini"
	if fmt == "codex":
		return "gpt"
	return "claude"


def resolve_provider_limits(cfg, path=None, defaults=None, provider=None):
	"""Merge base CFG with CFG['by_provider'][provider] when present (10.5.0)."""
	out = dict(defaults or {})
	if isinstance(cfg, dict):
		for k, v in cfg.items():
			if k != "by_provider":
				out[k] = v
		bp = cfg.get("by_provider")
		if isinstance(bp, dict):
			prov = provider or (provider_of_transcript(path) if path else (env_provider_hint() or "claude"))
			sub = bp.get(prov)
			if isinstance(sub, dict):
				out.update(sub)
	return out


def context_limits(provider, config, settings, model=None, state=None):
	"""Return the role-specific token limits shared by the dashboard and the hooks.

	Master limits, highest priority first: the dashboard's provider_rules.<provider>.master_context, the limit tuned for MODEL from
	the session statistics (<STATE>/context-limits.json, written by `master.py context-tune`; only when MODEL and STATE are given),
	then main_context(.by_provider) of the config, then 200000 / 300000. The tuned soft limit is used together with a tuned hard one.
	"""
	main = resolve_provider_limits(config.get("main_context"), provider=provider, defaults={"soft": 200000, "hard": 300000})
	sub = resolve_provider_limits(config.get("context_cap"), provider=provider, defaults={"tokens": 150000})
	rules = settings.get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	rule = rule if isinstance(rule, dict) else {}
	def limit(key, default):
		"""Return the positive integer the provider rule sets for KEY, else DEFAULT."""
		value = rule.get(key)
		return value if type(value) is int and value > 0 else int(default)
	soft_base, hard_base, tuned = int(main["soft"]), int(main["hard"]), None
	if model and state:
		tuned = _tuned_limits(state, model, config)
		if tuned:
			soft_base, hard_base = tuned
	hard = limit("master_context", hard_base)
	out = {"master_context": hard, "master_soft": min(soft_base, hard),
	       "agent_context": limit("agent_context", sub["tokens"]), "task_loop_enabled": rule.get("task_loop_enabled") is not False}
	if tuned and type(rule.get("master_context")) is not int:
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
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "context_tuning.py")
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = importlib.util.spec_from_file_location("session_master_context_tuning", path)
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	except Exception:
		mod = None
	_CONTEXT_TUNING_MODULE.append(mod)
	return mod


def _tuned_limits(state, model, config):
	"""Return (soft, hard) tuned for MODEL from context_tuning.py, or None (module missing, no result, tuning off)."""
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


def _unquote_arg(v):
	"""Return V without the JSON quoting Antigravity puts around string arguments."""
	if isinstance(v, str) and len(v) >= 2 and v[0] == '"' and v[-1] == '"':
		try:
			return json.loads(v)
		except Exception:
			return v[1:-1]
	return v


def _clean_agy_args(args):
	"""Return the Antigravity tool arguments ARGS with every string value unquoted ({} for a non-dict)."""
	if not isinstance(args, dict):
		return {}
	return {k: _unquote_arg(v) for k, v in args.items()}


def _inclusive_input(inp, cached):
	"""10.8.1: Codex `input_tokens` and Gemini `input` (promptTokenCount) already INCLUDE the cached part (cached <= input). Returns
	(context tokens, uncached input). A record with cached > input is treated as separate counts (input + cached)."""
	inp, cached = int(inp or 0), int(cached or 0)
	if cached <= inp:
		return inp, inp - cached
	return inp + cached, inp


def _claude_usage_real(r, u):
	"""10.8.1: False for Claude `<synthetic>` records (API error / interrupted turn) and all-zero usage: they are not a model request."""
	if ((r.get("message") or {}).get("model") or "") == "<synthetic>":
		return False
	return any(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))


def last_context_tokens(path, main_only=False, nbytes=524288):
	"""Return the last request's total context tokens (input + cache_read + cache_creation) for any provider."""
	fmt = detect_transcript_format(path)
	if fmt == "gemini-cli":
		try:
			with open(path, encoding="utf-8", errors="replace") as f:
				doc = json.load(f)
			for m in reversed(doc.get("messages") or []):
				t = m.get("tokens") or {}
				if t:
					return _inclusive_input(t.get("input"), t.get("cached"))[0]
		except Exception:
			pass
		return 0

	try:
		with open(path, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			lines = f.read().decode("utf-8", "replace").splitlines()
	except OSError:
		return 0

	for line in reversed(lines):
		try:
			r = json.loads(line)
		except Exception:
			continue
		if not isinstance(r, dict):
			continue
		if fmt == "antigravity":
			if r.get("type") == "PLANNER_RESPONSE" and (r.get("input_tokens") or r.get("cache_read_tokens")):
				return int(r.get("input_tokens") or 0) + int(r.get("cache_read_tokens") or 0)
		elif fmt == "codex":
			payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
			info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
			u = info.get("last_token_usage") or info.get("total_token_usage") or r.get("usage")
			if isinstance(u, dict) and (u.get("input_tokens") or u.get("cached_input_tokens")):
				return _inclusive_input(u.get("input_tokens"), u.get("cached_input_tokens"))[0]	# 10.8.1: cached is part of input
		else:
			if r.get("type") == "system" and r.get("subtype") == "compact_boundary":
				# a compaction after the last request: older usage records describe the dropped context
				post = (r.get("compactMetadata") or {}).get("postTokens")
				return int(post) if isinstance(post, (int, float)) else 0
			if r.get("type") != "assistant":
				continue
			if main_only and r.get("isSidechain"):
				continue
			u = (r.get("message") or {}).get("usage")
			if u and isinstance(u, dict) and _claude_usage_real(r, u):	# 10.8.1: skip <synthetic> / all-zero records
				return int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
	return 0


def last_model(path, main_only=True, nbytes=262144):
	"""Return the model id of the last real request in the transcript PATH (Claude, Codex, Gemini CLI), or "" when unknown."""
	fmt = detect_transcript_format(path)
	try:
		if fmt == "gemini-cli":
			with open(path, encoding="utf-8", errors="replace") as f:
				doc = json.load(f)
			for m in reversed(doc.get("messages") or []):
				if isinstance(m, dict) and m.get("model"):
					return str(m["model"])
			return ""
		with open(path, "rb") as f:
			f.seek(0, 2)
			f.seek(max(0, f.tell() - nbytes))
			lines = f.read().decode("utf-8", "replace").splitlines()
	except (OSError, ValueError):
		return ""
	for line in reversed(lines):
		try:
			r = json.loads(line)
		except ValueError:
			continue
		if not isinstance(r, dict):
			continue
		if fmt == "codex":
			p = r.get("payload") if isinstance(r.get("payload"), dict) else {}
			if r.get("type") == "turn_context" and p.get("model"):
				return str(p["model"])
		elif fmt == "claude" and r.get("type") == "assistant" and not (main_only and r.get("isSidechain")):
			model = (r.get("message") or {}).get("model") or ""
			if model and model != "<synthetic>":
				return str(model)
	return ""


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
	fmt = detect_transcript_format(path)
	if fmt == "gemini-cli":
		try:
			with open(path, encoding="utf-8", errors="replace") as f:
				doc = json.load(f)
			for m in reversed(doc.get("messages") or []):
				if m.get("tokens") and m.get("timestamp"):
					return _iso_to_epoch(m.get("timestamp"))
		except Exception:
			pass
		return None

	try:
		with open(path, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			lines = f.read().decode("utf-8", "replace").splitlines()
	except OSError:
		return None

	for line in reversed(lines):
		try:
			r = json.loads(line)
		except Exception:
			continue
		if not isinstance(r, dict):
			continue
		if fmt == "antigravity":
			if r.get("type") == "PLANNER_RESPONSE" and (r.get("input_tokens") or r.get("cache_read_tokens")):
				return _iso_to_epoch(r.get("created_at") or r.get("timestamp"))
		elif fmt == "codex":
			payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
			info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
			u = info.get("last_token_usage") or info.get("total_token_usage") or r.get("usage")
			if isinstance(u, dict) and (u.get("input_tokens") or u.get("cached_input_tokens")):
				return _iso_to_epoch(r.get("timestamp") or payload.get("timestamp"))
		else:
			if r.get("type") != "assistant":
				continue
			if main_only and r.get("isSidechain"):
				continue
			if (r.get("message") or {}).get("usage"):
				return _iso_to_epoch(r.get("timestamp"))
	return None


def last_assistant_text(path, nbytes=262144):
	"""Return text of the last assistant message across Claude, Antigravity, Gemini CLI, and Codex transcripts."""
	fmt = detect_transcript_format(path)
	if fmt == "gemini-cli":
		try:
			with open(path, encoding="utf-8", errors="replace") as f:
				doc = json.load(f)
			for m in reversed(doc.get("messages") or []):
				if m.get("type") in ("gemini", "assistant") and m.get("content"):
					return str(m["content"])
		except Exception:
			pass
		return ""

	try:
		with open(path, "rb") as f:
			f.seek(0, 2)
			size = f.tell()
			f.seek(max(0, size - nbytes))
			lines = f.read().decode("utf-8", "replace").splitlines()
	except OSError:
		return ""

	for line in reversed(lines):
		try:
			r = json.loads(line)
		except Exception:
			continue
		if not isinstance(r, dict):
			continue
		if fmt == "antigravity":
			if r.get("type") == "PLANNER_RESPONSE" and r.get("content"):
				return str(r["content"])
		elif fmt == "codex":
			payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
			if payload.get("type") == "message" and payload.get("role") == "assistant":
				parts = [c.get("text", "") for c in payload.get("content") or [] if isinstance(c, dict)]
				if any(t.strip() for t in parts):
					return "\n".join(parts)
		else:
			if r.get("type") != "assistant":
				continue
			content = (r.get("message") or {}).get("content")
			if isinstance(content, str):
				return content
			texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
			if any(t.strip() for t in texts):
				return "\n".join(texts)
	return ""


def parse_antigravity_transcript(path):
	"""Return the list of normalized events of an Antigravity transcript.jsonl for session-stats.py (empty when unreadable)."""
	events = []
	pending_calls = []  # queue of (name, args, ts) awaiting GENERIC result steps
	try:
		f = open(path, encoding="utf-8", errors="replace")
	except OSError:
		return events
	with f:
		for line in f:
			try:
				r = json.loads(line)
			except ValueError:
				continue
			if not isinstance(r, dict):
				continue
			ts = r.get("created_at") or r.get("timestamp")
			rtype = r.get("type")
			if rtype == "PLANNER_RESPONSE":
				calls = []
				for tc in r.get("tool_calls") or []:
					if not isinstance(tc, dict):
						continue
					raw_name = tc.get("name") or ""
					canon = canonical_tool_name(raw_name)
					args = _clean_agy_args(tc.get("args"))
					if raw_name == "run_command":
						args.setdefault("command", args.get("CommandLine") or "")
					elif raw_name in ("read_file", "edit_file", "write_file"):
						args.setdefault("file_path", args.get("Path") or "")
					elif raw_name == "invoke_subagent":
						args.setdefault("prompt", args.get("Prompt") or "")
						args.setdefault("description", args.get("Role") or "")
					calls.append((canon, args))
					pending_calls.append((canon, args, ts))
				events.append({
					"kind": "request",
					"ts": ts,
					"model": r.get("model") or "",
					"input": int(r.get("input_tokens") or 0),
					"cache_read": int(r.get("cache_read_tokens") or 0),
					"cache_creation": 0,
					"output": int(r.get("output_tokens") or 0),
					"tool_uses": calls,
				})
			elif rtype == "GENERIC" and pending_calls:
				canon, args, t_use = pending_calls.pop(0)
				content = r.get("content") or ""
				events.append({
					"kind": "tool_result",
					"ts": ts,
					"t_use": t_use,
					"tool": canon,
					"args": args,
					"chars": len(content) if isinstance(content, str) else len(json.dumps(content)),
				})
	return events


def parse_gemini_cli_transcript(path):
	"""Return the list of normalized events of a Gemini CLI session-*.json file (empty when unreadable)."""
	events = []
	try:
		with open(path, encoding="utf-8", errors="replace") as f:
			doc = json.load(f)
	except Exception:
		return events
	for m in doc.get("messages") or []:
		if not isinstance(m, dict):
			continue
		ts = m.get("timestamp")
		if m.get("type") in ("gemini", "assistant"):
			t = m.get("tokens") or {}
			calls = []
			for tc in m.get("toolCalls") or []:
				if not isinstance(tc, dict):
					continue
				canon = canonical_tool_name(tc.get("name") or "")
				args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
				calls.append((canon, args))
				res = tc.get("result") or ""
				events.append({
					"kind": "tool_result",
					"ts": ts,
					"t_use": ts,
					"tool": canon,
					"args": args,
					"chars": len(res) if isinstance(res, str) else len(json.dumps(res)),
				})
			events.append({
				"kind": "request",
				"ts": ts,
				"model": m.get("model") or "",
				# 10.8.1: Gemini `input` (promptTokenCount) includes `cached` (cachedContentTokenCount): uncached part only;
				# `thoughts` are NOT part of `output` (candidatesTokenCount) and stay added.
				"input": _inclusive_input(t.get("input"), t.get("cached"))[1],
				"cache_read": int(t.get("cached") or 0),
				"cache_creation": 0,
				"output": int(t.get("output") or 0) + int(t.get("thoughts") or 0),
				"tool_uses": calls,
			})
	return events


def parse_codex_transcript(path, include_timing=False, include_agents=False):
	"""Return the list of normalized events of an OpenAI Codex / GPT session JSONL file (empty when unreadable)."""
	events = []
	calls_by_id = {}
	model = ""
	effort = ""
	try:
		f = open(path, encoding="utf-8", errors="replace")
	except OSError:
		return events
	with f:
		for line in f:
			try:
				r = json.loads(line)
			except ValueError:
				continue
			if not isinstance(r, dict):
				continue
			ts = r.get("timestamp")
			rtype = r.get("type")
			payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
			if include_agents and rtype == "event_msg" and payload.get("type") == "sub_agent_activity" and payload.get("kind") == "started":
				events.append({"kind": "agent_started", "ts": ts, "agent_id": payload.get("agent_thread_id"),
				               "agent_path": payload.get("agent_path"), "model": payload.get("model"),
				               "effort": payload.get("reasoning_effort")})
			if include_timing and (rtype == "session_meta" or (
				rtype == "event_msg" and payload.get("type") in ("task_started", "task_complete", "turn_aborted")
			)):
				events.append({"kind": "session_meta" if rtype == "session_meta" else payload["type"], "ts": ts})
			if rtype in ("session_meta", "turn_context", "token_usage_record"):
				model = payload.get("model") or model
				# A new turn can change effort or omit it entirely.
				if rtype == "turn_context":
					effort = payload.get("effort") or payload.get("reasoning_effort") or ""
				if include_agents and rtype in ("session_meta", "turn_context"):
					events.append({"kind": rtype, "ts": ts, "session_id": payload.get("id"),
					               "model": model, "effort": effort})
			elif rtype == "event_msg" and payload.get("type") == "token_count":
				info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
				u = info.get("last_token_usage") or {}
				if u:
					# 10.8.1: Codex usage is inclusive: cached_input_tokens (and cache_write_input_tokens) are PART of input_tokens and
					# reasoning_output_tokens is PART of output_tokens (total_tokens == input_tokens + output_tokens): count each once.
					cached = int(u.get("cached_input_tokens") or 0)
					_ctx, fresh = _inclusive_input(u.get("input_tokens"), cached)
					cwrite = min(int(u.get("cache_write_input_tokens") or 0), fresh)
					events.append({
						"kind": "request",
						"ts": ts,
						"model": model or payload.get("model") or "gpt",
						**({"effort": effort} if isinstance(effort, str) and effort else {}),
						"input": fresh - cwrite,
						"cache_read": cached,
						"cache_creation": cwrite,
						"output": int(u.get("output_tokens") or 0),
						"tool_uses": [],
					})
			elif rtype == "response_item":
				ptype = payload.get("type")
				if ptype == "function_call":
					canon = canonical_tool_name(payload.get("name") or "")
					try:
						args = json.loads(payload.get("arguments") or "{}")
					except Exception:
						args = {"raw": payload.get("arguments") or ""}
					cid = payload.get("call_id") or ""
					calls_by_id[cid] = (canon, args, ts)
					events.append({
						"kind": "tool_use_only",
						"ts": ts,
						"tool": canon,
						"args": args,
					})
				elif ptype == "function_call_output":
					cid = payload.get("call_id") or ""
					canon, args, t_use = calls_by_id.get(cid, ("?", {}, ts))
					out = payload.get("output") or ""
					# Only expose the child identifier to dashboard consumers, never the tool output.
					link = {}
					if include_agents and canon == "Agent":
						try:
							resp = json.loads(out) if isinstance(out, str) else out
							if isinstance(resp, dict) and isinstance(resp.get("agent_id"), str):
								link["agent_id"] = resp["agent_id"]
						except ValueError:
							pass
					events.append({
						**link,
						"kind": "tool_result",
						"ts": ts,
						"t_use": t_use,
						"tool": canon,
						"args": args,
						"chars": len(out) if isinstance(out, str) else len(json.dumps(out)),
					})
	return events


def infer_provider_from_model(model_name):
	"""Return the provider id ("ollama", "claude", "gemini", "gpt") a model id belongs to, or "" when unknown.

	A local `name:tag` id (or an `ollama/` prefix) is checked first, so `gpt-oss:20b` is an Ollama model. The reasoning-model ids
	`o1`, `o3` and `o4` match only as a prefix, never inside another word.
	"""
	m = str(model_name or "").strip().lower()
	if not m:
		return ""
	if ":" in m or m.startswith("ollama/"):
		return "ollama"
	bare = m.rsplit("/", 1)[-1]
	if any(k in m for k in ("claude", "opus", "sonnet", "haiku", "fable")):
		return "claude"
	if any(k in m for k in ("gemini", "flash", "neon", "pro-high")):
		return "gemini"
	if "gpt" in m or "codex" in m or bare.startswith(("o1", "o3", "o4")):
		return "gpt"
	return ""
