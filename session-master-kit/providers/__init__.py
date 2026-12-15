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
import time


def _load_platform_compat():
	"""Load platform_compat.py (every OS-specific call of the kit) from this folder once, shared through sys.modules."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = importlib.util.spec_from_file_location("smk_platform_compat", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "platform_compat.py"))
			mod = importlib.util.module_from_spec(spec)
			sys.modules["smk_platform_compat"] = mod
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
	return mod


PC = _load_platform_compat()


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
	spec = importlib.util.spec_from_file_location(mod_name, path)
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


def detect_provider_available(provider):
	"""Best-effort local availability check for any provider in PROVIDERS."""
	meta = PROVIDER_METADATA.get(provider)
	if not meta:
		return False
	for b in meta.get("bins") or ():
		if PC.find_program(b, meta.get("bin_dirs") or ("$PATH",)):
			return True
	for d in meta.get("dirs") or ():
		if os.path.isdir(os.path.expanduser(d)):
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
	return os.path.expanduser("~/.cache/claude-master/" + os.path.basename(PC.strip_trailing_sep(os.path.abspath(project))))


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
	"""Return the configuration files that exist, in load order: <project>/<default host folder>/ (older location), then the kit folder."""
	kit_dir = kit_dir or os.path.join(project, "session-master-kit")
	return [p for p in (config_file(os.path.join(project, default_project_dir())), config_file(kit_dir)) if p]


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
	for k in tuple(k for p in providers() for k in p.SESSION_ID_ENVS):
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


KNOWN_PROVIDER_MODELS = {p.NAME: list(p.KNOWN_MODELS) for p in providers() if p.KNOWN_MODELS}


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


FAMILY_WORDS = (("light", ("haiku", "nano", "lite", "mini", "small", "flash", "7b")), ("mid", ("sonnet",)))	# model-family words of the non-premium tiers
MODEL_FAMILIES = ("opus", "sonnet", "haiku")	# short model aliases that stand for one family (folded into the full model id)
MODEL_SUFFIX_RE = re.compile(r":(?:" + "|".join(MODEL_FAMILIES) + r"|claude-[\w.-]+)$")	# ":<model>" at the end of a sub-agent label


def family_tier(model):
	"""Return the tier ("deep", "top", "light" or "mid") that family words in the model id MODEL give, or "" when none matches.

	The one keyword decision shared by every tier function: Provider.PREMIUM_KEYWORDS (top, deep) first, then FAMILY_WORDS
	("mini" and "flash" are light). A provider's model_tiers table still wins where a caller checks it before this fallback.
	"""
	name = str(model or "").lower()
	for prov in iter_providers():
		for word, tier in prov.PREMIUM_KEYWORDS:
			if word in name:
				return tier
	for tier, words in FAMILY_WORDS:
		if any(re.search(r"(?<!ge)" + w, name) for w in words):	# "gemini" is not "mini"
			return tier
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
	"""Exclusive lock on `<path>.lock` for a read-modify-write of the shared file PATH (best effort, never raises)."""

	def __init__(self, path):
		"""Remember the lock file name for PATH."""
		self.path = path + ".lock"
		self.f = None

	def __enter__(self):
		"""Open the lock file and wait for the exclusive lock (up to ~2 s on Windows)."""
		try:
			os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
			self.f = open(self.path, "a+")
			PC.lock_ex(self.f, timeout=2.0)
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
	norm_p = PC.strip_trailing_sep(os.path.abspath(project_dir))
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
	              for c in dict.fromkeys((norm_p, PC.posix_path(norm_p), json.dumps(norm_p)[1:-1])) if c)
	_PROJ_MENTION_CACHE[ckey] = {"match": matched, "sz": sz, "mt": mt}
	_PROJ_MENTION_CACHE_DIRTY = True
	return matched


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


def context_limits(provider, config, settings, model=None, state=None):
	"""Return the role-specific token limits shared by the dashboard and the hooks.

	Master limits, highest priority first: the limit applied to MODEL (dashboard button or `master.py context-tune --apply`, stored in
	<STATE>/context-limits.json with its soft limit; only when MODEL and STATE are given; works with the tuning off), the dashboard's
	provider_rules.<provider>.master_context / master_soft (provider-wide), the active limit of an older tuning run for MODEL (not
	applied; only with `context_tuning.enabled`), then main_context(.by_provider) of the config, then 200000 / 300000. The tuning
	itself only recommends. A soft limit is never above its hard limit.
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
	       "agent_context": limit("agent_context", sub["tokens"]), "task_loop_enabled": rule.get("task_loop_enabled") is not False}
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
			spec = importlib.util.spec_from_file_location("session_master_context_tuning", path)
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


def _last_record(path, fn, nbytes, default, main_only=False, tail=True):
	"""Run the provider's record function FN ("ctx_from_record", ...) over the newest records of the transcript PATH, newest first.

	The first record for which it returns a 1-tuple gives the answer; DEFAULT when none does or the file cannot be read.
	"""
	fmt = detect_transcript_format(path)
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


def last_model(path, main_only=True, nbytes=262144):
	"""Return the model id of the last real request in the transcript PATH, or "" when unknown."""
	return _last_record(path, "model_from_record", nbytes, "", main_only)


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
