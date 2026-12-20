#!/usr/bin/env python3
"""Optional local helper LLM: a free model on an Ollama-compatible server for small background jobs.

On by default when a backend is available (an installed AI CLI, or a configured Ollama model). The helper only does work whose result no agent step depends on: every call has a deadline and a no-helper fallback
(the server may sleep, be busy or load a model for a minute), and only one request runs at a time per state folder. Hooks never call
it. First use: reranking the keyword results of `doc-search.py q` and `code-search.py q`; when the helper is off, unreachable, busy
or too slow, the plain keyword order is printed unchanged.

Configuration ("helper_llm" in session-master-config.json; `"helper_llm": true` is short for {"enabled": true}):
  enabled         auto      master switch: unset = on when at least one backend is available (an installed AI CLI the Providers
                            settings do not switch off, or ollama with "model"/"embed_model"); false = off; env
                            SESSION_MASTER_HELPER_LLM=0|off forces it off, 1|on forces it on
  host            null      server URL; default: the "ollama_host" setting (SESSION_MASTER_OLLAMA_HOST, OLLAMA_HOST, local default)
  model           ""        chat/generate model for `helper ask` and for reranking when no embed_model is set
  embed_model     ""        embedding model (e.g. nomic-embed-text); preferred for reranking (fast, cached per text)
  timeout         120       seconds for `helper ask`
  search          true      rerank doc-search/code-search `q` results while the helper is enabled
  search_timeout  8         seconds for one whole rerank (all requests); past it the keyword order is used
  rerank_top_n    12        keyword results handed to the helper (the best -k of them are printed)
  connect_timeout 1.5       seconds for the TCP reachability check before each request
  down_ttl        60        seconds an unreachable or failing server is skipped without a new attempt
  options         {"temperature": 0}   Ollama "options" for chat/generate requests (e.g. num_ctx, num_predict)
  keep_alive      null      Ollama keep_alive value sent with requests (e.g. "30m"); null = the server's default
  think           null      Ollama "think" value for reasoning models (false, true, "low"); null = not sent
  backends        auto      cached quota order or ordered backend names for `helper ask` (and chat-mode reranking): "ollama", "claude", "gemini", "gpt"
                            (codex), "opencode", "aider", "copilot". Listing a name enables it. Empty = default order (ollama, opencode,
                            claude, gemini, gpt, copilot, aider) with ollama always tried and every installed CLI, unless the Providers
                            settings hold an explicit list (general-settings.json "enabled_providers", follow_master_only false):
                            then a CLI not in that list is off. opencode also needs a free model
  backend_models  {}        model per backend (default: claude "haiku"; ollama uses "model"; opencode must be a free model, see below)
  ipv4_only       false     resolve the server's host name over IPv4 only (AF_INET, no fallback; an unresolvable name = unreachable).
                            Default: IPv4 first, AF_UNSPEC when the name has no IPv4 address; the address is cached per process and the
                            original Host header is kept. Avoids the ~5 s IPv6 lookup wait of mDNS names (NAME.local) on macOS.

AI CLI backends (one non-interactive call each; the prompt goes through stdin or one argv element, cwd = a fresh temp folder, no tools
or edit permission where the CLI has such a flag, deadline then kill of the process group; the first backend that answers wins,
a timeout or non-zero exit goes on to the next, and with none left the caller keeps its no-helper fallback):
  claude    claude -p --no-session-persistence --safe-mode --tools= [--model M]            (prompt: stdin)
  gemini    gemini [-m M] -p PROMPT                                                         (prompt: argv)
  gpt       codex exec --sandbox read-only --skip-git-repo-check --ephemeral [-m M] -      (prompt: stdin)
  opencode  opencode run [-m M] PROMPT                                  (free models only: "opencode/...-free" or "...:free")
  aider     aider --no-git --no-auto-commits ... [--model M] --message PROMPT              (prompt: argv)
  copilot   copilot -p PROMPT -s --no-ask-user --no-custom-instructions --deny-tool=shell --deny-tool=write [--model M]
Providers without a headless mode (cursor, windsurf, cline, kiro) are only detected. `helper status` lists every provider with its
binary, headless capability, enabled flag, model and last latency (detection = shutil.which, no network, cached per process).
Only the ollama backend and explicitly listed "backends" rerank search results; the other CLIs are too slow for the search budget.

Endpoints: POST /api/chat (falls back to /api/generate when the server has no chat endpoint), POST /api/embed (falls back to the
older /api/embeddings), GET /api/tags for `helper status`. Files in the state folder: helper-llm.jsonl (timing and counts only,
never prompts, queries or answers), helper-llm-down.json (skip marker), helper-llm.lock (the one running request),
helper-embed.sqlite (embedding cache keyed by model and text hash).

  master.py helper status [--json]                                   configuration, reachability, installed models, latencies
  master.py helper ask [--backend B] [--model M] [--timeout S] [--system TEXT] [--json] PROMPT|-   one chat answer (- = prompt from
                                                                     stdin; --model applies to B or to the first backend tried)
  master.py helper index [--docs] [--code] [--limit N]               embed every doc section / code symbol into the cache
"""
import array
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

from smk.base import platform_compat as PC
from smk.search import paths
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOG_FILE = "helper-llm.jsonl"
DOWN_FILE = "helper-llm-down.json"
LOCK_FILE = "helper-llm.lock"
LOG_MAX_BYTES = 262144
SNIPPET_CHARS = 600	# characters of one candidate sent to the helper (heading/signature first)

DEFAULTS = {
	"enabled": False,
	"host": None,
	"model": "",
	"embed_model": "",
	"timeout": 120.0,
	"search": True,
	"search_timeout": 8.0,
	"rerank_top_n": 12,
	"connect_timeout": 1.5,
	"down_ttl": 60.0,
	"options": {"temperature": 0},
	"keep_alive": None,
	"think": None,
	"ipv4_only": False,
	"backends": [],
	"backend_models": {},
}
_NUMBERS = ("timeout", "search_timeout", "connect_timeout", "down_ttl")
_STRINGS = ("model", "embed_model")
_PROVIDERS = []


class HelperError(Exception):
	"""A helper request failed; the message is a short reason for logs and fallback notes (never prompt text)."""


def _providers():
	"""Return the provider registry next to this file (loaded once), or None when it cannot be loaded."""
	if not _PROVIDERS:
		try:
			_PROVIDERS.append(_KL.providers(KIT_DIR))
		except Exception:
			_PROVIDERS.append(None)
	return _PROVIDERS[0]


def helper_config(config, state=None, project=None):
	"""Return the "helper_llm" settings of the kit CONFIG merged over DEFAULTS, with the env switch applied.

	A bare boolean is short for {"enabled": BOOL}. Values of the wrong type keep their default. SESSION_MASTER_HELPER_LLM=0/off/false
	forces enabled off and 1/on/true forces it on (a model is still needed for any request). With STATE (the kit state folder) and no
	explicit setting, the helper is on ("enabled_source" "auto") when at least one backend is available (see auto_available).
	"""
	raw = config.get("helper_llm") if isinstance(config, dict) else None
	if isinstance(raw, bool):
		raw = {"enabled": raw}
	cfg = dict(DEFAULTS)
	if state is not None or isinstance(raw, dict) and raw.get("embed_db"):
		cfg["embed_db"] = paths.embedding(project or os.getcwd(), config or {}, state or ".")
	cfg["enabled_source"] = "default"
	cfg["options"] = dict(DEFAULTS["options"])
	cfg["backends"] = []
	cfg["backend_models"] = {}
	if isinstance(raw, dict):
		for k, v in raw.items():
			if k not in DEFAULTS:
				continue
			if k in ("enabled", "search", "ipv4_only"):
				if isinstance(v, bool):
					cfg[k] = v
					if k == "enabled":
						cfg["enabled_source"] = "config"
			elif k in _NUMBERS:
				if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
					cfg[k] = float(v)
			elif k == "rerank_top_n":
				if isinstance(v, int) and not isinstance(v, bool) and v >= 2:
					cfg[k] = min(v, 100)
			elif k in _STRINGS:
				if isinstance(v, str):
					cfg[k] = v.strip()
			elif k == "host":
				if isinstance(v, str) and v.strip():
					cfg[k] = v.strip()
			elif k == "options":
				if isinstance(v, dict):
					cfg[k] = dict(v)
			elif k == "backends":
				if isinstance(v, list):
					names = [BACKEND_ALIASES.get(str(x).strip().lower(), str(x).strip().lower()) for x in v]
					cfg[k] = [n for i, n in enumerate(names) if n in BACKEND_ORDER and n not in names[:i]]
			elif k == "backend_models":
				if isinstance(v, dict):
					cfg[k] = {BACKEND_ALIASES.get(str(a).strip().lower(), str(a).strip().lower()): str(b).strip()
					          for a, b in v.items() if isinstance(b, str)}
			else:
				cfg[k] = v
	env = (os.environ.get("SESSION_MASTER_HELPER_LLM") or "").strip().lower()
	if env in ("0", "off", "false", "no"):
		cfg["enabled"] = False
		cfg["enabled_source"] = "env"
	elif env in ("1", "on", "true", "yes"):
		cfg["enabled"] = True
		cfg["enabled_source"] = "env"
	elif cfg["enabled_source"] == "default" and state is not None and auto_available(cfg, state, config):
		cfg["enabled"] = True
		cfg["enabled_source"] = "auto"
	return cfg


def base_url(cfg):
	"""Return the server's base URL: cfg host, else the kit's Ollama host setting, else the provider's local default."""
	P = _providers()
	if P is not None:
		return P.ollama_base_url(cfg.get("host")) if cfg.get("host") else P.ollama_base_url()
	return (cfg.get("host") or "").rstrip("/")


def state_dir(project, config):
	"""Return the kit state folder of PROJECT: $SESSION_MASTER_DIR (or a provider alias), else config "state_dir", else the default."""
	P = _providers()
	if P is None:	# standalone copy without providers/: the kit's local state folder
		return os.path.join(os.path.abspath(project), "session-master-kit", ".state")
	return P.state_dir(project, config if isinstance(config, dict) else {})


# ---- availability: skip marker, one-request lock, timing log -------------------------------------------------------

def _now():
	"""Return the wall-clock time in seconds (a function so tests can replace it)."""
	return time.time()


def down_reason(state, cfg):
	"""Return the reason the server was marked down less than cfg down_ttl seconds ago, or None."""
	try:
		with open(os.path.join(state, DOWN_FILE), encoding="utf-8") as f:
			d = json.load(f)
		if _now() - float(d.get("ts", 0)) < float(cfg.get("down_ttl", DEFAULTS["down_ttl"])) and d.get("url") == base_url(cfg):
			return str(d.get("reason") or "down")
	except Exception:
		pass
	return None


def mark_down(state, cfg, reason):
	"""Write the skip marker: requests to this server are skipped for down_ttl seconds. Errors are ignored."""
	try:
		os.makedirs(state, exist_ok=True)
		with open(os.path.join(state, DOWN_FILE), "w", encoding="utf-8") as f:
			json.dump({"ts": round(_now(), 3), "url": base_url(cfg), "reason": str(reason)[:200]}, f)
	except Exception:
		pass


def clear_down(state):
	"""Remove the skip marker after a successful request. Errors are ignored."""
	try:
		os.remove(os.path.join(state, DOWN_FILE))
	except OSError:
		pass


def _lock_expired(path):
	"""Return True when the lock file at PATH is past the expiry its holder wrote (a crashed request); unreadable = 60 s by mtime."""
	try:
		with open(path, encoding="utf-8") as f:
			d = json.load(f)
		if PC.pid_alive(d.get("pid")) is False:	# the holder was killed: no wait for its expiry
			return True
		return _now() > float(d["ts"]) + float(d["max_age"])
	except (OSError, ValueError, KeyError, TypeError):
		try:
			return _now() - os.path.getmtime(path) > 60.0
		except OSError:
			return False


def try_lock(state, max_age):
	"""Return a lock token when this process may send a request now, else None (another request is running). Never waits.

	The lock is a file created exclusively; it records the holder's own MAX_AGE (its longest possible request), and only a lock
	past that expiry (a crashed request) is taken over, so a short search never breaks a long `helper index` run.
	"""
	path = os.path.join(state, LOCK_FILE)
	try:
		os.makedirs(state, exist_ok=True)
	except OSError:
		return None
	token = "%d-%s" % (os.getpid(), os.urandom(8).hex())	# no time: the clock of Windows can stand still between two calls
	for _ in range(2):
		try:
			fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
			try:
				os.write(fd, json.dumps({"pid": os.getpid(), "ts": _now(), "max_age": float(max_age), "token": token}).encode())
			finally:
				os.close(fd)
			return (path, token)
		except FileExistsError:
			if not _lock_expired(path):
				return None
			# Take over atomically: move the stale file to a unique name first, so two contenders cannot both delete a lock
			# the other has just created. A moved file that turns out to be live is put back.
			stale = "%s.stale-%d-%d" % (path, os.getpid(), int(time.time() * 1000))
			try:
				PC.replace_atomic(path, stale)
			except OSError:
				return None
			if not _lock_expired(stale):
				try:
					if not PC.move_exclusive(stale, path):
						os.remove(stale)
				except OSError:
					pass
				return None
			try:
				os.remove(stale)
			except OSError:
				pass
		except OSError:
			return None
	return None


def unlock(lock):
	"""Release a lock token of try_lock(); a lock another process has taken over meanwhile is left alone. Errors are ignored."""
	if not lock:
		return
	path, token = lock
	try:
		with open(path, encoding="utf-8") as f:
			if json.load(f).get("token") != token:
				return
		os.remove(path)
	except (OSError, ValueError, AttributeError):
		pass


def log_event(state, op, ms, ok, **fields):
	"""Append one timing line to <state>/helper-llm.jsonl (op, ms, ok and counts; never text). Errors are ignored."""
	try:
		os.makedirs(state, exist_ok=True)
		path = os.path.join(state, LOG_FILE)
		rec = {"ts": round(_now(), 3), "op": op, "ms": round(float(ms), 1), "ok": bool(ok)}
		rec.update({k: v for k, v in fields.items() if v is not None})
		sf = PC.state_files()
		with sf.locked(path, sf.HOOK_WAIT):	# parallel writers lose no line (Windows appends are not atomic)
			with open(path, "a", encoding="utf-8") as f:
				f.write(json.dumps(rec, separators=(",", ":")) + "\n")
			if os.path.getsize(path) > LOG_MAX_BYTES:
				with open(path, encoding="utf-8", errors="replace") as f:
					tail = f.readlines()[-1000:]
				tmp = "%s.%d.tmp" % (path, os.getpid())
				with open(tmp, "w", encoding="utf-8") as f:
					f.writelines(tail)
				PC.replace_atomic(tmp, path)
	except Exception:
		pass


def read_log(state, n=500):
	"""Return the newest N parsed lines of the timing log (oldest first)."""
	out = []
	try:
		with open(os.path.join(state, LOG_FILE), encoding="utf-8", errors="replace") as f:
			lines = f.readlines()[-n:]
	except OSError:
		return out
	for ln in lines:
		try:
			d = json.loads(ln)
		except ValueError:
			continue
		if isinstance(d, dict):
			out.append(d)
	return out


# ---- HTTP ----------------------------------------------------------------------------------------------------------

def _request_url(url, cfg=None):
	"""Return (URL, Host header value or None) with the host name resolved IPv4-first (see providers.resolve_url).

	cfg["ipv4_only"] true = AF_INET only: a name without an IPv4 address raises HelperError instead of falling back to AF_UNSPEC.
	Loopback names, address literals and https URLs stay unchanged (no Host header).
	"""
	P = _providers()
	if P is None:
		return url, None
	only = bool(cfg and cfg.get("ipv4_only"))
	try:
		return P.resolve_url(url, only)
	except OSError as ex:
		raise HelperError("unreachable (%s)" % ex)
	except Exception:
		return url, None


def check_reachable(cfg, timeout=None):
	"""Raise HelperError when no TCP connection to the server opens within cfg connect_timeout (or TIMEOUT) seconds."""
	import socket
	from urllib.parse import urlsplit
	parts = urlsplit(_request_url(base_url(cfg), cfg)[0])
	port = parts.port or (443 if parts.scheme == "https" else 80)
	try:
		socket.create_connection((parts.hostname, port), timeout=float(timeout or cfg["connect_timeout"])).close()
	except Exception as ex:
		raise HelperError("unreachable (%s)" % type(ex).__name__)


def _http(method, path, cfg, payload=None, timeout=10.0):
	"""Send one JSON request to the server and return the decoded JSON answer; raise HelperError on any failure.

	An HTTP 404 raises HelperError with the reason starting "404" so callers can try an older endpoint.
	"""
	import urllib.error
	import urllib.request
	url, host_header = _request_url(base_url(cfg) + path, cfg)
	data = json.dumps(payload).encode("utf-8") if payload is not None else None
	headers = {"Content-Type": "application/json"}
	if host_header:
		headers["Host"] = host_header
	req = urllib.request.Request(url, data=data, method=method, headers=headers)
	try:
		with urllib.request.urlopen(req, timeout=max(0.2, float(timeout))) as resp:
			body = resp.read()
	except urllib.error.HTTPError as ex:
		detail = ""
		try:
			detail = json.loads(ex.read().decode("utf-8", "replace")).get("error", "")
		except Exception:
			pass
		raise HelperError("%d %s" % (ex.code, str(detail)[:120]))
	except Exception as ex:
		raise HelperError("timeout" if "timed out" in str(ex).lower() else "request failed (%s)" % type(ex).__name__)
	try:
		return json.loads(body.decode("utf-8", "replace"))
	except ValueError:
		raise HelperError("answer is not JSON")


def _http_provider():
	"""Return the provider that speaks the model server protocol (the first HTTP_BACKENDS one); raise HelperError without one."""
	if not HTTP_BACKENDS:
		raise HelperError("no HTTP backend registered")
	return _providers().get_provider(HTTP_BACKENDS[0])


def list_models(cfg, timeout=5.0):
	"""Return the model names the server reports (Provider.helper_models); raise HelperError when it does not answer."""
	return _http_provider().helper_models(lambda method, path, payload=None: _http(method, path, cfg, payload, timeout))


def chat(cfg, prompt, system=None, model=None, timeout=None):
	"""Return the model's answer text for PROMPT (Provider.helper_chat; each request gets TIMEOUT seconds); raise HelperError."""
	model = model or cfg.get("model")
	if not model:
		raise HelperError("no model configured (helper_llm.model)")
	timeout = float(timeout or cfg["timeout"])
	text = _http_provider().helper_chat(lambda method, path, payload=None: _http(method, path, cfg, payload, timeout), cfg, prompt, system, model)
	if not isinstance(text, str):
		raise HelperError("answer has no text")
	return text.strip()


def embed(cfg, texts, model=None, timeout=10.0):
	"""Return one embedding vector (list of floats) per text of TEXTS (Provider.helper_embed, TIMEOUT seconds in all); raise HelperError."""
	model = model or cfg.get("embed_model")
	if not model:
		raise HelperError("no embedding model configured (helper_llm.embed_model)")
	deadline = time.monotonic() + float(timeout)

	def request(method, path, payload=None):
		"""Send one request within the time that is left."""
		left = deadline - time.monotonic()
		if left <= 0:
			raise HelperError("timeout")
		return _http(method, path, cfg, payload, left)

	vecs = _http_provider().helper_embed(request, texts, model)
	if not isinstance(vecs, list) or len(vecs) != len(texts) or not all(isinstance(v, list) and v for v in vecs):
		raise HelperError("embedding answer has the wrong shape")
	return [[float(x) for x in v] for v in vecs]


# ---- backends: ollama HTTP and one-shot AI CLI calls ---------------------------------------------------------------

def _backend_registry():
	"""Return (BACKEND_ORDER, BACKEND_ALIASES, CLI_SPECS, HTTP_BACKENDS) from the Provider HELPER_* attributes of the registry.

	BACKEND_ORDER: providers with a HELPER_PRIORITY, lowest first. BACKEND_ALIASES: Provider.ALIASES -> provider id. CLI_SPECS: provider id
	-> HELPER_CLI. HTTP_BACKENDS: providers the helper reaches through the local model server HTTP API (HELPER_HTTP). All are empty
	when providers/__init__.py cannot be loaded.
	"""
	P = _providers()
	provs = list(P.iter_providers()) if P is not None else []
	ranked = sorted((p for p in provs if p.HELPER_PRIORITY is not None), key=lambda p: p.HELPER_PRIORITY)
	return (tuple(p.NAME for p in ranked), {a: p.NAME for p in provs for a in p.ALIASES},
	        {p.NAME: dict(p.HELPER_CLI) for p in provs if p.HELPER_CLI}, tuple(p.NAME for p in provs if p.HELPER_HTTP))


# CLI_SPECS argv: {prompt} is replaced by the prompt text; without it the prompt goes to stdin. The model flag + name are inserted
# after the first "sub" argv items (a sub-command such as exec/run).
BACKEND_ORDER, BACKEND_ALIASES, CLI_SPECS, HTTP_BACKENDS = _backend_registry()
_WHICH = {}
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def is_free_model(model, name=None):
	"""Return True when MODEL is a free model of the backend NAME (Provider.is_free_model), or of any free-only backend without NAME."""
	P = _providers()
	if P is None:
		return False
	if name:
		prov = P.get_provider(name)
		return bool(prov and prov.is_free_model((model or "").strip()))
	return any(P.get_provider(n).is_free_model((model or "").strip()) for n, spec in CLI_SPECS.items() if spec.get("free_only"))


def cli_path(name):
	"""Return the executable path of the CLI backend NAME (shutil.which over its binary names), or None. Cached per process and PATH."""
	spec = CLI_SPECS.get(name)
	if not spec:
		return None
	key = (name, os.environ.get("PATH", ""))
	if key not in _WHICH:
		found = None
		for b in spec["bins"]:
			found = PC.find_program(b, spec.get("dirs") or ("$PATH",))
			if found:
				break
		_WHICH[key] = found
	return _WHICH[key]


def provider_choice(state, config=None):
	"""Return the provider ids the Providers settings explicitly choose, or None when they are untouched (master-only default).

	Untouched means every installed CLI is a candidate; once the settings hold a list (follow_master_only false), a provider that is
	not in it is switched off for the helper.
	"""
	P = _providers()
	if P is None:
		return None
	try:
		s = P.saved_settings(state, config if isinstance(config, dict) else {})
		names = [p for p in (s.get("enabled_providers") or []) if isinstance(p, str)]
		return None if s.get("follow_master_only", True) or not names else names
	except Exception:
		return None


def backend_model(cfg, name, override=None):
	"""Return the model for backend NAME: OVERRIDE, else cfg backend_models, else (HTTP backend: cfg model; CLI: its HELPER_CLI default)."""
	m = override or cfg.get("backend_models", {}).get(name)
	if m:
		return m
	return cfg.get("model") if name in HTTP_BACKENDS else CLI_SPECS[name]["model"]


def backend_list(cfg, state, config=None, rank=True):
	"""Return the backend names to try, in order: cfg "backends" (listing enables) or the default order filtered by the Providers settings.

	In the default order an HTTP backend is always a candidate (its own errors explain a missing model); a CLI is a candidate when it is
	installed and the Providers settings do not switch it off (see provider_choice); a "free_only" CLI also needs a free model. Listed CLIs that are not
	installed are skipped here (status shows them as missing).
	"""
	explicit = cfg.get("backends")
	if explicit and explicit != "auto":
		names = [n for n in explicit if n in HTTP_BACKENDS or cli_path(n)]
	else:
		choice = provider_choice(state, config)
		names = [n for n in BACKEND_ORDER if n in HTTP_BACKENDS or (cli_path(n) and (choice is None or n in choice)
		         and not (CLI_SPECS[n].get("free_only") and not is_free_model(backend_model(cfg, n), n)))]
	return _quota_order(names, state, config, explicit and explicit != "auto") if rank else names


def _quota_order(names, state, config, explicit):
	"""Exclude exhausted helpers, keeping a configured list in the given order."""
	if not names or not state or not os.path.isfile(os.path.join(KIT_DIR, "provider_quota.py")):
		return names
	pq = _KL.load("smk_helper_quota", os.path.join(KIT_DIR, "provider_quota.py"), shared=True)
	order, _ = pq.cached_order(state, config, _providers().saved_settings(state, config), backends=names)
	return [n for n in names if n in order] if explicit else order


def auto_available(cfg, state, config=None):
	"""Return True when at least one backend can serve a request: a CLI of backend_list, or ollama with a chat or embedding model set."""
	names = backend_list(cfg, state, config, rank=False)
	return any(n not in HTTP_BACKENDS or cfg.get("model") or cfg.get("embed_model") for n in names)


def _kill(proc):
	"""Kill PROC and its process group (POSIX) or tree-less process (Windows); errors are ignored."""
	PC.kill_tree(proc)


def cli_chat(name, prompt, system=None, model=None, timeout=60.0):
	"""Return the answer text of one non-interactive call to the AI CLI NAME; raise HelperError (not installed, free-model filter,
	timeout, non-zero exit, empty answer). The CLI runs in a fresh temp folder; its process group is killed at the deadline."""
	spec = CLI_SPECS[name]
	exe = cli_path(name)
	if not exe:
		raise HelperError("%s not installed" % name)
	if spec.get("free_only") and not is_free_model(model, name):
		raise HelperError("%s needs a free model (set backend_models.%s to a free model id)" % (name, name))
	text = ((system + "\n\n") if system else "") + prompt
	argv = [exe] + [text if a == "{prompt}" else a for a in spec["argv"]]
	if model:
		argv[1 + spec.get("sub", 0):1 + spec.get("sub", 0)] = spec["model_flag"] + [model]
	use_stdin = "{prompt}" not in spec["argv"]
	P = _providers()
	work = P.temp_folder(P.project_dir(KIT_DIR), "helper") if P else tempfile.mkdtemp(prefix="smk-helper-")
	env = dict(os.environ, NO_COLOR="1")
	try:
		kw = PC.session_kwargs()
		proc = subprocess.Popen(argv, stdin=subprocess.PIPE if use_stdin else subprocess.DEVNULL, stdout=subprocess.PIPE,
		                        stderr=subprocess.PIPE, cwd=work, env=env, **kw)
		try:
			out, _err = proc.communicate(text.encode("utf-8") if use_stdin else None, timeout=max(0.5, float(timeout)))
		except subprocess.TimeoutExpired:
			_kill(proc)
			try:
				proc.communicate(timeout=5)
			except Exception:
				pass
			raise HelperError("timeout")
		if proc.returncode != 0:
			raise HelperError("%s exit %s" % (name, proc.returncode))
	except OSError as ex:
		raise HelperError("%s failed to start (%s)" % (name, type(ex).__name__))
	finally:
		shutil.rmtree(work, ignore_errors=True)
	answer = _ANSI.sub("", out.decode("utf-8", "replace")).strip()
	if not answer:
		raise HelperError("%s gave an empty answer" % name)
	return answer


def _http_chat(cfg, state, prompt, system, model, timeout, respect_down):
	"""Return the Ollama answer (model check, optional skip marker, reachability, chat); with RESPECT_DOWN failures write the skip marker."""
	if not model:
		raise HelperError("no model configured (helper_llm.model)")
	if respect_down:
		reason = down_reason(state, cfg)
		if reason:
			raise HelperError("skipped (%s)" % reason)
	try:
		check_reachable(cfg)
		return chat(cfg, prompt, system=system, model=model, timeout=timeout)
	except HelperError as ex:
		if respect_down:
			mark_down(state, cfg, str(ex))
		raise


def run_chat(cfg, state, config, prompt, system=None, model=None, timeout=None, only=None, respect_down=False):
	"""Return (answer, backend, model) from the first backend that answers; raise HelperError with every reason when none does.

	ONLY (a backend name) tries just that backend. MODEL applies to ONLY, else to the first backend tried. The TIMEOUT budget (default
	cfg timeout) is split: each backend gets an equal share of what is left. Timings are the caller's business (it logs backend and ms, never text).
	"""
	names = _quota_order([only], state, config, True) if only else backend_list(cfg, state, config)
	if not names:
		raise HelperError("no helper backend available (install an AI CLI, list one in helper_llm.backends, or tick one in the Providers settings)")
	deadline = time.monotonic() + float(timeout or cfg["timeout"])
	fails = []
	for i, name in enumerate(names):
		left = deadline - time.monotonic()
		if left <= 0.2:
			fails.append((name, "timeout"))
			break
		mdl = backend_model(cfg, name, model if (only or i == 0) else None)
		share = left / (len(names) - i)	# a hung backend must not use the whole budget: the rest is split among those still to try
		try:
			if name in HTTP_BACKENDS:
				return _http_chat(cfg, state, prompt, system, mdl, share, respect_down), name, mdl
			return cli_chat(name, prompt, system, mdl, share), name, mdl
		except HelperError as ex:
			fails.append((name, str(ex)))
	if len(fails) == 1 and len(names) == 1:
		raise HelperError(fails[0][1])
	raise HelperError("; ".join("%s: %s" % f for f in fails))


# ---- embedding cache -----------------------------------------------------------------------------------------------

def _embed_db(state, path=None, timeout=10):
	"""Open the embedding cache, creating its parent folder if needed."""
	path = path or paths.embedding(".", {}, state)
	os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
	c = sqlite3.connect(path, timeout=timeout)
	c.execute("pragma journal_mode=wal")
	c.execute("create table if not exists emb(key text primary key, model text, dim int, vec blob, ts real)")
	# Keep five-column inserts working for older writers. Trust a unit marker only
	# while it matches the exact bytes, even after an in-place replacement.
	c.execute("create table if not exists emb_unit(key text primary key, checksum blob) without rowid")
	c.execute("create trigger if not exists emb_unit_delete after delete on emb "
	          "begin delete from emb_unit where key=old.key; end")
	return c


def _key(model, text):
	"""Return the cache key of TEXT embedded by MODEL (sha1 of both)."""
	return hashlib.sha1((model + "\0" + text).encode("utf-8", "replace")).hexdigest()


def unit_vector(vector):
	"""Normalize before float32 storage so the provider's scale cannot overflow the cache."""
	norm = math.hypot(*vector)
	if not 0 < norm < math.inf:
		raise ValueError("Invalid embedding")
	return [x / norm for x in vector]


def _mark_unit(c, key, blob):
	"""Record a unit vector in the same transaction as its bytes."""
	c.execute("insert or replace into emb_unit values(?,?)", (key, hashlib.sha256(blob).digest()))


def cached_units(c, model, keys, *, migrate=False):
	"""Read one batch. Legacy rows are normalized in memory and upgraded only by writable callers."""
	marked = c.execute("select 1 from sqlite_master where type='table' and name='emb_unit'").fetchone()
	source = "checksum from emb left join emb_unit using(key)" if marked else "null from emb"
	sql = "select key,dim,vec,%s where model=? and key in (%s)" % (source, ",".join("?" * len(keys)))
	for key, dim, blob, checksum in c.execute(sql, [model, *keys]).fetchall():
		if not isinstance(dim, int) or dim <= 0 or not isinstance(blob, bytes) or len(blob) != dim * 4:
			yield key, None
			continue
		vector = array.array("f", blob)
		if checksum is None or checksum != hashlib.sha256(blob).digest():
			try:
				vector = array.array("f", unit_vector(vector))
			except ValueError:
				yield key, None
				continue
			if migrate:
				# A concurrent rebuild may have replaced this row since the read.
				unit = vector.tobytes()
				if c.execute("update emb set vec=? where key=? and model=? and dim=? and vec=?",
				             (unit, key, model, dim, blob)).rowcount:
					_mark_unit(c, key, unit)
		yield key, vector


def cached_embeddings(cfg, state, texts, deadline, batch=16, *, embed_fn=None, db_timeout=10, compact=False, refresh=False):
	"""Return one vector per text of TEXTS, from the cache or embedded now (new ones are stored); raise HelperError.

	DEADLINE is a time.monotonic() value; past it the remaining texts are not sent and HelperError("timeout") is raised.
	With compact=True keep unit vectors as float arrays. Fresh and cached results use the same precision.
	With refresh=True skip cache reads and replace each batch only after inference succeeds.
	"""
	model = cfg["embed_model"]
	keys = [_key(model, t) for t in texts]
	out = {}
	c = _embed_db(state, cfg.get("embed_db"), timeout=db_timeout)
	try:
		lookup = [] if refresh else keys
		for i in range(0, len(lookup), 500):
			part = lookup[i:i + 500]
			for k, vector in cached_units(c, model, part, migrate=True):
				if vector is None:
					raise sqlite3.DatabaseError("Invalid cached embeddings")
				out[k] = vector if compact else list(vector)
			c.commit()
		todo = [i for i, k in enumerate(keys) if k not in out]
		for j in range(0, len(todo), batch):
			left = deadline - time.monotonic()
			if left <= 0:
				raise HelperError("timeout")
			idx = todo[j:j + batch]
			vecs = (embed_fn or embed)(cfg, [texts[i] for i in idx], timeout=left)
			for i, v in zip(idx, vecs):
				vector = array.array("f", unit_vector(v))
				out[keys[i]] = vector if compact else list(vector)
				blob = vector.tobytes()
				c.execute("insert or replace into emb values(?,?,?,?,?)", (keys[i], model, len(vector), blob, _now()))
				_mark_unit(c, keys[i], blob)
			c.commit()
	finally:
		c.close()
	return [out[k] for k in keys]


def _cosine(a, b):
	"""Return the cosine similarity of two vectors (0.0 when either is all zeros or the sizes differ)."""
	if len(a) != len(b):
		return 0.0
	dot = sum(x * y for x, y in zip(a, b))
	na = math.sqrt(sum(x * x for x in a))
	nb = math.sqrt(sum(y * y for y in b))
	return dot / (na * nb) if na and nb else 0.0


# ---- reranking -----------------------------------------------------------------------------------------------------

def doc_chunk_text(heading, text):
	"""Return the text of one doc-search section as the helper sees it (heading path, then the start of the section)."""
	return (heading + "\n" + (text or ""))[:SNIPPET_CHARS]


def code_symbol_text(kind, owner, name, sig, doc):
	"""Return the text of one code-search symbol as the helper sees it (kind, qualified name, signature, doc comment)."""
	q = ((owner + ".") if owner else "") + (name or "")
	return ("%s %s\n%s\n%s" % (kind or "", q, sig or "", doc or "")).strip()[:SNIPPET_CHARS]


def search_mode(cfg):
	"""Return how results are reranked: "embed" (embed_model set), "chat" (only model set) or None (off or no model)."""
	if not cfg.get("enabled") or not cfg.get("search"):
		return None
	if cfg.get("embed_model"):
		return "embed"
	if cfg.get("model") or cfg.get("backends"):
		return "chat"
	return None


RERANK_SYSTEM = "You rank search results for a question. Answer only with passage numbers separated by commas, best first."


def _rerank_prompt(query, docs):
	"""Return the chat prompt that asks for the passage numbers of DOCS ordered by relevance to QUERY."""
	parts = ["Question: " + query, "", "Passages:"]
	for i, d in enumerate(docs, 1):
		parts.append("[%d] %s" % (i, " ".join(d.split())[:400]))
	parts += ["", "List the numbers of the passages that best answer the question, most relevant first. Numbers only."]
	return "\n".join(parts)


def parse_order(answer, n):
	"""Return the 0-based order of N passages from a model ANSWER such as "3, 1, 2"; unnamed passages follow in their old order.

	Returns None when the answer names no valid passage number (the caller then keeps the keyword order).
	"""
	seen = []
	for m in re.findall(r"\d+", answer or ""):
		i = int(m) - 1
		if 0 <= i < n and i not in seen:
			seen.append(i)
	if not seen:
		return None
	return seen + [i for i in range(n) if i not in seen]


def rerank(cfg, state, query, docs, tool="search"):
	"""Return (order, note): ORDER is the new 0-based order of DOCS, or None to keep the keyword order; NOTE is a short reason line.

	Never raises and never waits for another request: off, no model, marked down, busy (another request runs), unreachable,
	errors and the search_timeout budget all return None with the reason. Successful and failed attempts are timed in the log.
	"""
	mode = search_mode(cfg)
	if mode is None or len(docs) < 2:
		return None, None
	explicit = mode == "chat" and bool(cfg.get("backends"))	# backends listed: each backend does its own reachability and skip marker
	reason = None if explicit else down_reason(state, cfg)
	if reason:
		return None, "helper skipped (%s; retry after %s)" % (reason, PC.format_seconds(cfg["down_ttl"]))
	lock = try_lock(state, float(cfg["search_timeout"]) + 5.0)
	if not lock:
		log_event(state, "rerank", 0, False, mode=mode, tool=tool, n=len(docs), reason="busy")
		return None, "helper busy (another request is running)"
	t0 = time.monotonic()
	deadline = t0 + float(cfg["search_timeout"])
	try:
		used = None
		if not explicit:
			check_reachable(cfg, min(float(cfg["connect_timeout"]), float(cfg["search_timeout"])))
		if mode == "embed":
			vecs = cached_embeddings(cfg, state, [query] + list(docs), deadline)
			q = vecs[0]
			scores = [_cosine(q, v) for v in vecs[1:]]
			order = sorted(range(len(docs)), key=lambda i: (-scores[i], i))
		else:
			left = deadline - time.monotonic()
			if left <= 0.2:
				raise HelperError("timeout")
			if explicit:
				answer, used, _m = run_chat(cfg, state, None, _rerank_prompt(query, docs), system=RERANK_SYSTEM, timeout=left, respect_down=True)
			else:
				answer = chat(cfg, _rerank_prompt(query, docs), system=RERANK_SYSTEM, timeout=left)
			order = parse_order(answer, len(docs))
			if order is None:
				raise HelperError("answer named no passage")
		ms = (time.monotonic() - t0) * 1000.0
		clear_down(state)
		log_event(state, "rerank", ms, True, mode=mode, tool=tool, n=len(docs))
		model = cfg["embed_model"] if mode == "embed" else (used or cfg["model"])
		return order, "reranked by helper %s (%s, %d results, %.0f ms)" % (model, mode, len(docs), ms)
	except Exception as ex:
		ms = (time.monotonic() - t0) * 1000.0
		why = str(ex) if isinstance(ex, HelperError) else "error (%s)" % type(ex).__name__
		# A timeout of an embedding batch keeps the vectors finished so far in the cache: the next try is faster, so the helper stays up.
		if why != "answer named no passage" and not explicit and not (mode == "embed" and why.startswith("timeout")):
			mark_down(state, cfg, why)
		log_event(state, "rerank", ms, False, mode=mode, tool=tool, n=len(docs), reason=why[:80])
		return None, "helper not used (%s); keyword order" % why
	finally:
		unlock(lock)


# ---- CLI (master.py helper ...) ------------------------------------------------------------------------------------

USAGE = ("usage: master.py helper status [--json]\n"
         "       master.py helper ask [--backend B] [--model M] [--timeout S] [--system TEXT] [--json] PROMPT|-\n"
         "       master.py helper index [--docs] [--code] [--limit N]\n")


def _opt(args, flag):
	"""Remove FLAG and its value from ARGS (a list) and return the value, or None; raise ValueError when the value is missing."""
	if flag not in args:
		return None
	i = args.index(flag)
	if i + 1 >= len(args):
		raise ValueError(flag)
	v = args[i + 1]
	del args[i:i + 2]
	return v


def _median(values):
	"""Return the median of a non-empty list of numbers."""
	v = sorted(values)
	n = len(v)
	return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def latency_summary(state):
	"""Return {op: {"count", "ok", "median_ms", "last_ms"}} from the newest timing log lines (successful requests for the times)."""
	out = {}
	for r in read_log(state):
		op = str(r.get("op") or "?")
		e = out.setdefault(op, {"count": 0, "ok": 0, "times": [], "last_ms": None})
		e["count"] += 1
		if r.get("ok"):
			e["ok"] += 1
			e["times"].append(float(r.get("ms") or 0))
			e["last_ms"] = r.get("ms")
	for e in out.values():
		e["median_ms"] = round(_median(e["times"]), 1) if e["times"] else None
		del e["times"]
	return out


def backend_status(cfg, state, config=None):
	"""Return one dict per provider id: installed (binary path), headless (has a one-shot mode), enabled, order, model, last_ms.

	Detection only (shutil.which and the Providers settings file); no network and no CLI is started.
	"""
	P = _providers()
	provs = P.provider_ids() if P is not None else list(BACKEND_ORDER)
	chosen = backend_list(cfg, state, config)
	choice = provider_choice(state, config)
	last = {}
	for r in read_log(state):
		if r.get("ok") and r.get("backend"):
			last[r["backend"]] = r.get("ms")
	out = []
	for name in provs:
		headless = name in BACKEND_ORDER
		path = cli_path(name) if name in CLI_SPECS else None
		if not path and P is not None and name not in CLI_SPECS:
			prov = P.get_provider(name)
			for b in prov.BINS:	# Provider.BINS: the executables that show the host (or local model server) is installed
				path = path or PC.find_program(b, prov.BIN_DIRS)
		d = {"name": name, "installed": bool(path), "path": path, "headless": headless,
		     "enabled": name in (cfg.get("backends") or []) or not cfg.get("backends") and (cfg["enabled"] if name in HTTP_BACKENDS else
		                (choice is None or name in choice) if headless else name in (choice or ())),
		     "order": chosen.index(name) + 1 if name in chosen else None, "last_ms": last.get(name)}
		if headless:
			m = backend_model(cfg, name)
			d["model"] = m or "-"
			if CLI_SPECS.get(name, {}).get("free_only") and not is_free_model(m, name):
				d["note"] = "needs a free model"
		out.append(d)
	return out


def status(cfg, state, probe=True, config=None):
	"""Return the helper status: configuration, skip marker, lock, server answer (installed models), latencies and every backend."""
	d = {"enabled": cfg["enabled"], "enabled_source": cfg.get("enabled_source", "default"), "url": base_url(cfg), "model": cfg["model"], "embed_model": cfg["embed_model"],
	     "search": cfg["search"], "search_mode": search_mode(cfg), "timeout": cfg["timeout"], "search_timeout": cfg["search_timeout"],
	     "down": down_reason(state, cfg), "latency": latency_summary(state), "backends": backend_status(cfg, state, config)}
	lock = os.path.join(state, LOCK_FILE)
	d["busy"] = os.path.exists(lock) and not _lock_expired(lock)
	if probe:
		t0 = time.monotonic()
		try:
			check_reachable(cfg)
			models = list_models(cfg, timeout=max(3.0, float(cfg["connect_timeout"])))
			d["reachable"] = True
			d["models"] = models
			d["tags_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
			names = set(models) | {m.split(":")[0] for m in models if m.endswith(":latest")}
			for key in ("model", "embed_model"):
				if cfg[key]:
					d[key + "_installed"] = cfg[key] in names
		except HelperError as ex:
			d["reachable"] = False
			d["error"] = str(ex)
	return d


def _print_status(d):
	"""Print the status dict of status() as short lines."""
	src = {"auto": " (automatic: a backend is available)", "config": " (helper_llm.enabled)", "env": " (SESSION_MASTER_HELPER_LLM)"}.get(d.get("enabled_source"), "")
	print("helper LLM: %s  server %s" % (("ENABLED" + src) if d["enabled"] else ("off" + (src or " (no backend available)")), d["url"]))
	for key, label in (("model", "chat model"), ("embed_model", "embedding model")):
		inst = d.get(key + "_installed")
		print("  %-16s %s%s" % (label, d[key] or "-", "" if inst is None else ("  installed" if inst else "  NOT INSTALLED")))
	print("  search rerank    %s (budget %s)" % (d["search_mode"] or "off", PC.format_seconds(d["search_timeout"])))
	if "reachable" in d:
		print("  server           %s" % (("reachable, %d model(s), /api/tags %.0f ms" % (len(d["models"]), d["tags_ms"]))
		                              if d["reachable"] else "NOT reachable: " + d.get("error", "")))
	if d["down"]:
		print("  skip marker      %s" % d["down"])
	if d["busy"]:
		print("  busy             a request is running (helper-llm.lock)")
	print("  backends (order = used by helper ask):")
	for b in d.get("backends", []):
		flags = ", ".join(x for x in (("installed" if b["installed"] else "missing"), ("headless" if b["headless"] else "detect only"),
		                              ("enabled" if b["enabled"] else "not enabled")) if x)
		print("    %-9s %-2s %s  model %s%s%s" % (b["name"], b["order"] or "-", flags, b.get("model", "-"),
		      "" if b["last_ms"] is None else ", last %s ms" % b["last_ms"], "  (%s)" % b["note"] if b.get("note") else ""))
	for op, e in sorted(d["latency"].items()):
		print("  %-16s %d call(s), %d ok, median %s ms, last %s ms" % (op, e["count"], e["ok"], e["median_ms"], e["last_ms"]))


def _index_texts(project, config, state, docs, code, limit):
	"""Return the texts `helper index` embeds: doc sections and/or code symbols from the search indexes (missing indexes skipped)."""
	P = _providers()
	rag = (P.env_rag_dir() if P is not None else None) or os.path.join(state, "rag")
	projects = P.project_registry(KIT_DIR) if P and config.get("projects") else None
	files = paths.indexes(project, config, rag, projects, projects.current() if projects else "home")
	texts = []
	if docs:
		p = files["doc"]
		if os.path.isfile(p):
			c = sqlite3.connect(p, timeout=10)
			try:
				texts += [doc_chunk_text(h, t) for h, t in c.execute("select heading, text from chunks order by path, l1")]
			finally:
				c.close()
		else:
			print("helper index: no doc index at %s (run doc-search.py index first)" % p)
	if code:
		p = files["code"]
		if os.path.isfile(p):
			c = sqlite3.connect(p, timeout=10)
			try:
				texts += [code_symbol_text(*r) for r in c.execute("select kind, owner, name, sig, doc from sym where kind != 'ref' order by path, line")]
			finally:
				c.close()
		else:
			print("helper index: no code index at %s (run code-search.py index first)" % p)
	return texts[:limit] if limit else texts


def cli(args, config, state, project):
	"""Run `master.py helper status|ask|index ...`; return the exit code (2 = usage, 3 = helper off or failed)."""
	args = list(args)
	cfg = helper_config(config, state, project)
	sub = args.pop(0) if args else "status"
	try:
		if sub == "status":
			as_json = "--json" in args
			args = [a for a in args if a != "--json"]
			if args:
				raise ValueError(args[0])
			d = status(cfg, state, config=config)
			if as_json:
				print(json.dumps(d, indent=1, sort_keys=True))
			else:
				_print_status(d)
			return 0
		if sub == "ask":
			only = _opt(args, "--backend")
			only = BACKEND_ALIASES.get((only or "").lower(), (only or "").lower()) or None
			if only == "auto":
				only = None
				cfg = dict(cfg, backends=[])
			if only and only not in BACKEND_ORDER:
				raise ValueError("--backend " + only)
			model = _opt(args, "--model")
			timeout = _opt(args, "--timeout")
			system = _opt(args, "--system")
			as_json = "--json" in args
			args = [a for a in args if a != "--json"]
			if not args or any(a.startswith("--") for a in args):
				raise ValueError(args[0] if args else "PROMPT")
			prompt = sys.stdin.read() if args == ["-"] else " ".join(args)
			if not cfg["enabled"]:
				sys.stderr.write("helper ask: the helper LLM is off (helper_llm.enabled=false or SESSION_MASTER_HELPER_LLM=0, or no backend: install an AI CLI or set helper_llm.model)\n")
				return 3
			lock = try_lock(state, float(timeout or cfg["timeout"]) + 5.0)
			if not lock:
				sys.stderr.write("helper ask: another helper request is running; try again later\n")
				return 3
			t0 = time.monotonic()
			try:
				text, used, used_model = run_chat(cfg, state, config, prompt, system=system, model=model,
				                                  timeout=float(timeout) if timeout else None, only=only)
			except HelperError as ex:
				log_event(state, "ask", (time.monotonic() - t0) * 1000.0, False, reason=str(ex)[:80])
				sys.stderr.write("helper ask: %s\n" % ex)
				return 3
			finally:
				unlock(lock)
			ms = (time.monotonic() - t0) * 1000.0
			clear_down(state)
			log_event(state, "ask", ms, True, backend=used)
			if as_json:
				print(json.dumps({"backend": used, "model": used_model, "ms": round(ms, 1), "text": text}))
			else:
				print(text)
			return 0
		if sub == "index":
			limit = _opt(args, "--limit")
			want_docs, want_code = "--docs" in args, "--code" in args
			args = [a for a in args if a not in ("--docs", "--code")]
			if args:
				raise ValueError(args[0])
			if not want_docs and not want_code:
				want_docs = want_code = True
			if not cfg["enabled"] or not cfg["embed_model"]:
				sys.stderr.write("helper index: needs \"helper_llm\": {\"enabled\": true, \"embed_model\": ...}\n")
				return 3
			texts = _index_texts(project, config, state, want_docs, want_code, int(limit) if limit else 0)
			lock = try_lock(state, 86400.0 + 5.0)
			if not lock:
				sys.stderr.write("helper index: another helper request is running; try again later\n")
				return 3
			t0 = time.monotonic()
			try:
				check_reachable(cfg)
				cached_embeddings(cfg, state, texts, time.monotonic() + 86400.0)
			except HelperError as ex:
				log_event(state, "index", (time.monotonic() - t0) * 1000.0, False, n=len(texts), reason=str(ex)[:80])
				sys.stderr.write("helper index: %s\n" % ex)
				return 3
			finally:
				unlock(lock)
			ms = (time.monotonic() - t0) * 1000.0
			log_event(state, "index", ms, True, n=len(texts))
			print("helper index: %d text(s) embedded or cached with %s in %s -> %s" % (len(texts), cfg["embed_model"], PC.format_seconds(ms / 1000.0),
			      cfg["embed_db"]))
			return 0
		raise ValueError(sub)
	except ValueError as ex:
		sys.stderr.write(USAGE + "  missing or wrong: %s\n" % ex)
		return 2
