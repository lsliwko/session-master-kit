#!/usr/bin/env python3
"""Ollama / local OpenAI-compatible servers: every Ollama-specific constant and function of the kit (interface and defaults: Provider in smk/providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import json
import os
import re
import time

from .base import Provider
from .view import KIT_DIR as _KIT_DIR


class OllamaProvider(Provider):
	"""The Ollama / local OpenAI-compatible servers provider."""

	NAME = "ollama"
	SELF_COMPACT_REASON = "does not apply: the program that uses the model holds the conversation"
	LOCAL_MODELS = True
	LABEL = "Ollama / Local"
	HOOKS_FILE = "OpenAI-compatible local endpoint"
	BINS = ("ollama", "llama-server", "lms")
	DIRS = ("~/.ollama",)
	ENVS = ("OLLAMA_HOST", "OLLAMA_MODELS")
	SESSION_ENVS = ("OLLAMA_SESSION_ID",)
	SESSION_ID_ENVS = ("OLLAMA_SESSION_ID",)
	SUBAGENT_CLI = "ollama run"
	EFFORT_LEVELS = ("false", "true", "low", "medium", "high")
	MODEL_ID_CASE_SENSITIVE = False
	CLAIM_PRIORITY = 0	# asked first in infer_provider_from_model: `name:tag` ids are local models whatever the name says
	_MISSING_MODEL = re.compile(r"""\bmodel\s+(?:(?P<q>["'`]).*?(?P=q)\s+)?(?:is\s+)?(?:not\s+(?:found|installed|available)|does\s+not\s+exist)""", re.I | re.S)
	LOCAL = True	# a local model server: no per-token price, models come from the server
	CACHE_TTL_NOTE = "OLLAMA_KEEP_ALIVE on the server sets how long a model stays loaded; keep the default of 5 minutes"
	CACHE_TTL_RECOMMENDED = "5m"
	CACHE_LIFETIME_MINUTES = 5
	TIERS = {"top": "qwen2.5-coder:32b", "mid": "qwen2.5-coder:14b", "light": "qwen2.5-coder:7b", "deep": "deepseek-r1:32b"}
	PRICING = {
		"qwen": (0.0, 0.0, 0.0, 0.0),
		"llama": (0.0, 0.0, 0.0, 0.0),
		"ollama": (0.0, 0.0, 0.0, 0.0),
	}
	SKILL_PATH = ".agents/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "Ollama host agent"
	SKILL_NOTE = "Ollama is a model backend; its host agent must load and follow these instructions."
	MODEL_WINDOWS = {"qwen": 128000, "llama": 128000}
	DEFAULT_RULE = {
		"complexity": "very_low",
		"instructions": "Zero-cost local model ($0) for boilerplate, quick code/doc lookups, summaries, and offline checks.",
	}
	MODEL_LIST_NOTES = {"unavailable": "Ollama model probe unavailable"}
	HELPER_PRIORITY = 0
	HELPER_HTTP = True	# the helper talks to the Ollama HTTP API (chat + embeddings), not to a CLI
	EMBED_MODEL_SETTING = "ollama_embed_model"
	_DEFAULT_URL = "http://127.0.0.1:11434"
	_TAGS_PATH = "/api/tags"	# lists the installed models

	_OLLAMA_PROBE_TTL = 60.0	# seconds a successful /api/tags answer is reused within one process
	_OLLAMA_PROBE_FAIL_TTL = 15.0	# seconds an unreachable server is not asked again
	_OLLAMA_PROBE_CACHE = {}	# url -> (time, status, models); servers on other hosts only
	_OLLAMA_PROBE_RUNNING = set()	# urls a background refresh is asking right now
	_RESOLVE_CACHE = {}	# host name -> (time, IPv4 address or None)

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N is an Ollama / local OpenAI-compatible server or CLI."""
		return n in ("ollama", "llama-server", "lms")

	def claims_model(self, name):
		"""True when the model id NAME (lower case) is a local Ollama model (`name:tag` or an `ollama/` prefix)."""
		return ":" in name or name.startswith("ollama/")

	def _norm_local_model(self, name):
		"""Return NAME lower-cased and stripped, without a trailing ':latest' (the form Ollama model names are compared in)."""
		s = str(name or "").strip().lower()
		if s.endswith(":latest"):
			s = s[:-7]
		return s

	def model_installed(self, model_name, installed_models):
		"""Return True if MODEL_NAME matches any name in INSTALLED_MODELS (treating :latest as optional)."""
		target = self._norm_local_model(model_name)
		if not target:
			return False
		for m in (installed_models or ()):
			if self._norm_local_model(m) == target:
				return True
		return False

	def effort_args(self, model, effort):
		"""Set the CLI's optional-value think flag without changing the model ID."""
		return ["--think=" + effort] if effort else []

	def model_effort_levels(self):
		"""Return levels for installed tags of the GPT-OSS family."""
		return {name: ("low", "medium", "high") for name in self.offered_models() if self._norm_local_model(name).split(":")[0] == "gpt-oss"}

	def offered_models(self):
		"""Read installed model names from local manifests without contacting the server."""
		from pathlib import Path
		from urllib.parse import urlsplit
		try:
			if not self._is_loopback_host(urlsplit(self._base_url()).hostname or ""):
				return []
			root = Path(os.environ.get("OLLAMA_MODELS") or "~/.ollama/models").expanduser() / "manifests"
			models = set()
			for path in root.glob("*/*/*/*"):
				if path.is_file():
					host, namespace, model, tag = path.relative_to(root).parts
					name = "/".join(part for part in (host if host != "registry.ollama.ai" else "", namespace if namespace != "library" else "", model) if part)
					models.add(name + ":" + tag)
					if tag == "latest":
						models.add(name)
			return sorted(models)
		except (OSError, ValueError, RuntimeError):
			return []

	def local_models(self, timeout=None):
		"""Return (status, models) of the Ollama server through providers.probe_ollama_models (the name tests and plugins patch).

		Without TIMEOUT the probe is called with no arguments, so a replacement that takes none keeps working.
		"""
		return self.P.probe_ollama_models() if timeout is None else self.P.probe_ollama_models(timeout=timeout)

	def _host_setting(self):
		"""Return the Ollama host the kit should talk to, or None for the local default.

		Order: SESSION_MASTER_OLLAMA_HOST, then "ollama_host" in the project configuration (session-master-config.json; the project is
		env_project_dir() or the folder above the kit folder), then OLLAMA_HOST. The configuration comes before OLLAMA_HOST because that
		variable often holds a local server's bind address (0.0.0.0) rather than the host to query.
		"""
		v = (os.environ.get("SESSION_MASTER_OLLAMA_HOST") or "").strip()
		if v:
			return v
		project = self.P.env_project_dir() or os.path.dirname(_KIT_DIR)
		try:
			c = self.P.load_config(project).get("ollama_host")
		except Exception:
			c = None
		if isinstance(c, str) and c.strip():
			return c.strip()
		return (os.environ.get("OLLAMA_HOST") or "").strip() or None

	def _base_url(self, value=None):
		"""Client URL of the Ollama server: VALUE, else host_setting(), else http://127.0.0.1:11434.

		The scheme defaults to http and the port to 11434 (Ollama's own default when the value has no port, e.g. the bind value
		0.0.0.0); the wildcard bind addresses 0.0.0.0 / [::] are reached via the loopback address.
		"""
		host = (self.P.ollama_host_setting() if value is None else value) or self._DEFAULT_URL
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

	def _probe_models(self, timeout=0.5):
		"""Return (status, models), distinguishing a loopback timeout from an unavailable endpoint."""
		env_override = os.environ.get("SESSION_MASTER_OLLAMA_MODELS")
		if env_override is not None:
			out = []
			for part in env_override.split(","):
				s = part.strip()
				if s and s not in out:
					out.append(s)
			return ("available" if out else "empty"), out
		url = self.P.ollama_base_url() + self._TAGS_PATH
		from urllib.parse import urlsplit
		if self._is_loopback_host(urlsplit(url).hostname or ""):
			return self.P._probe_ollama_url(url, timeout)	# a local server answers fast: no cache, a model pulled a second ago shows at once
		now = time.time()
		hit = self._OLLAMA_PROBE_CACHE.get(url)
		if hit and now - hit[0] < (self._OLLAMA_PROBE_TTL if hit[1] != "unavailable" else self._OLLAMA_PROBE_FAIL_TTL):
			return hit[1], list(hit[2])
		if not hit:
			return self._refresh_probe(url, timeout)
		# an expired answer is used once more while a thread asks again: a host that is asleep costs several seconds per lookup
		if url not in self._OLLAMA_PROBE_RUNNING:
			import threading
			self._OLLAMA_PROBE_RUNNING.add(url)
			threading.Thread(target=self._refresh_probe, args=(url, timeout), daemon=True).start()
		return hit[1], list(hit[2])

	def _refresh_probe(self, url, timeout):
		"""Ask the server at URL now, store the answer in the probe cache and return it as (status, models)."""
		try:
			status, models = self.P._probe_ollama_url(url, timeout)
			self._OLLAMA_PROBE_CACHE[url] = (time.time(), status, list(models))
			return status, models
		finally:
			self._OLLAMA_PROBE_RUNNING.discard(url)

	def _is_loopback_host(self, h):
		"""Return True for localhost and loopback literals (127.x, ::1)."""
		h = h.strip("[]").lower()
		return h in ("localhost", "::1") or h.startswith("127.")

	def _resolve_url(self, url, ipv4_only=False):
		"""Return (URL with its host NAME replaced by an address, original Host header value or None).

		A name lookup over all address families waits for an IPv6 answer first; for mDNS names (host.local) that answer often never
		comes, and each new connection then takes about 5 s. The lookup here asks for IPv4 (AF_INET) first and falls back to
		AF_UNSPEC (an IPv6 address is bracketed in the URL) when the name has no IPv4 address; the address is cached per process for
		10 minutes. The caller sends the returned Host header value so virtual hosts keep working. With IPV4_ONLY the AF_UNSPEC
		fallback is skipped and an unresolvable name raises OSError. Literals, loopback names and https URLs (the certificate is checked
		against the name) come back unchanged with None. A name that cannot be resolved raises OSError too (opening the URL would only
		repeat the slow lookup); that result is kept for _OLLAMA_PROBE_FAIL_TTL seconds.
		"""
		import socket
		from urllib.parse import urlsplit, urlunsplit
		parts = urlsplit(url)
		host = parts.hostname or ""
		if not host or self._is_loopback_host(host) or re.match(r"^[0-9.]+$", host) or ":" in host or parts.scheme == "https":
			return url, None
		key = host + ("|ipv4" if ipv4_only else "")
		hit = self._RESOLVE_CACHE.get(key)
		if hit and time.time() - hit[0] < (600 if hit[1] else self._OLLAMA_PROBE_FAIL_TTL):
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
			self._RESOLVE_CACHE[key] = (time.time(), addr)
		if not addr:
			raise OSError("no %saddress for %s" % ("IPv4 " if ipv4_only else "", host))
		netloc = ("[%s]" % addr if ":" in addr else addr) + (":%d" % parts.port if parts.port else "")
		return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment)), host + (":%d" % parts.port if parts.port else "")

	def _ipv4_only(self, config=None):
		"""Return True when the configuration says "helper_llm": {"ipv4_only": true} (resolve Ollama host names over AF_INET only)."""
		try:
			if config is None:
				config = self.P.load_config(self.P.env_project_dir() or os.path.dirname(_KIT_DIR))
			raw = config.get("helper_llm") if isinstance(config, dict) else None
			return bool(isinstance(raw, dict) and raw.get("ipv4_only") is True)
		except Exception:
			return False

	def _probe_url(self, url, timeout):
		"""Ask one Ollama server for /api/tags; return (status, models) like probe_models().

		Loopback servers get at most 2 s. A server elsewhere on the network (e.g. another machine running Ollama) gets at least 3 s
		and at most 10 s, because a sleeping or busy host answers slower; the result is cached by probe_models().
		"""
		import socket
		from urllib.parse import urlsplit
		host = ""
		try:
			import urllib.request
			host = urlsplit(url).hostname or ""
			host_header = None
			if self._is_loopback_host(host):
				timeout = max(0.05, min(float(timeout), 2.0))
			else:
				timeout = max(3.0, min(float(timeout), 10.0))
				url, host_header = self.P.resolve_url(url, self.P.ollama_ipv4_only())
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
		except Exception as error:
			if isinstance(getattr(error, "reason", error), (TimeoutError, socket.timeout)) and self._is_loopback_host(host):
				return "timeout", []
			return "unavailable", []

	# ---- helper LLM requests (REQUEST: see Provider.helper_models in base.py) ----

	def _local_embedding_request(self, url, deadline):
		"""Return a direct, loopback-only JSON transport. Never use a proxy or follow a redirect with private text."""
		import http.client
		import ipaddress
		from urllib.parse import urlsplit
		parts = urlsplit(url)
		host = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
		if (parts.scheme not in ("http", "https") or parts.username is not None or parts.query or parts.fragment
				or not ipaddress.ip_address(host).is_loopback):
			raise ValueError("Expected a local Ollama server")
		connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
		port = parts.port

		def request(method, path, payload=None):
			"""Keep all requests within one search budget."""
			left = deadline - time.monotonic()
			if left <= 0:
				raise TimeoutError()
			conn = connection(host, port, timeout=left)
			try:
				body = json.dumps(payload).encode() if payload is not None else None
				conn.request(method, parts.path.rstrip("/") + path, body, {"Content-Type": "application/json"})
				with conn.getresponse() as response:
					if response.status != 200:
						missing = response.status == 404 and self.helper_missing_model(response.read(4096))
						raise ValueError("404 model not found" if missing else str(response.status))
					return json.loads(response.read(8 * 1024 * 1024))
			finally:
				conn.close()
		return request

	def _local_embedding_tag(self, request, model):
		"""Require an installed local model and return its cache identity. Never send text to a cloud tag."""
		for row in request("GET", self._TAGS_PATH).get("models", []):
			name = (row.get("name") or row.get("model") or "") if isinstance(row, dict) else ""
			if name not in (model, model + ":latest"):
				continue
			if row.get("remote_host") or row.get("remote_model") or re.search(r"[:-]cloud(?:$|:)", name, re.I):
				continue
			return name + "@" + str(row.get("digest") or "")
		return None

	def helper_models(self, request):
		"""Return the model names of GET /api/tags."""
		d = request("GET", self._TAGS_PATH)
		out = []
		for m in (d.get("models") if isinstance(d, dict) else None) or []:
			nm = m.get("name") or m.get("model") if isinstance(m, dict) else None
			if isinstance(nm, str) and nm and nm not in out:
				out.append(nm)
		return out

	def helper_missing_model(self, body):
		"""Return True for a JSON error that names a model which is not there; other texts may hold the word too."""
		try:
			error = json.loads(body).get("error")
		except (AttributeError, ValueError):
			return False
		code, text = (error.get("code"), error.get("message")) if isinstance(error, dict) else (None, error)
		return code == "model_not_found" or isinstance(text, str) and bool(self._MISSING_MODEL.search(text))

	def _no_endpoint(self, ex):
		"""Return True when the request error EX is a 404 of a server without the endpoint (a missing model is named in the text)."""
		return str(ex).startswith("404") and "model" not in str(ex).lower()

	def helper_chat(self, request, cfg, prompt, system, model):
		"""Return the answer of POST /api/chat, or of /api/generate on servers without it.

		Thinking output of reasoning models (the separate "thinking" field) is dropped; only the answer text is returned.
		"""
		payload = {"options": dict(cfg.get("options") or {})}
		payload.update({k: cfg[k] for k in ("keep_alive", "think") if cfg.get(k) is not None})
		payload.update(model=model, stream=False)
		msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
		try:
			d = request("POST", "/api/chat", dict(payload, messages=msgs))
		except Exception as ex:
			if not self._no_endpoint(ex):
				raise
			payload["prompt"] = prompt
			if system:
				payload["system"] = system
			d = request("POST", "/api/generate", payload)
			return d.get("response") if isinstance(d, dict) else None
		msg = d.get("message") if isinstance(d, dict) else None
		return msg.get("content") if isinstance(msg, dict) else None

	def helper_embed(self, request, texts, model, keep_alive=None):
		"""Return the vectors of POST /api/embed, or of the older /api/embeddings (one request per text)."""
		keep = {} if keep_alive is None else {"keep_alive": keep_alive}

		def post(path, payload):
			"""One embedding request with keep_alive; a server that refuses the field gets it without."""
			try:
				return request("POST", path, {**payload, **keep})
			except Exception as ex:
				if not keep or not str(ex).startswith("400"):
					raise
				keep.clear()
				return request("POST", path, payload)

		try:
			d = post("/api/embed", {"model": model, "input": list(texts)})
			return d.get("embeddings") if isinstance(d, dict) else None
		except Exception as ex:
			if not self._no_endpoint(ex):
				raise
		out = []
		for t in texts:
			d = post("/api/embeddings", {"model": model, "prompt": t})
			out.append(d.get("embedding") if isinstance(d, dict) else None)
		return out


PROVIDER = OllamaProvider()
