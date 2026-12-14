#!/usr/bin/env python3
"""Optional local helper LLM: a free model on an Ollama-compatible server for small background jobs.

Off by default. The helper only does work whose result no agent step depends on: every call has a deadline and a no-helper fallback
(the server may sleep, be busy or load a model for a minute), and only one request runs at a time per state folder. Hooks never call
it. First use: reranking the keyword results of `doc-search.py q` and `code-search.py q`; when the helper is off, unreachable, busy
or too slow, the plain keyword order is printed unchanged.

Configuration ("helper_llm" in session-master-config.json; `"helper_llm": true` is short for {"enabled": true}):
  enabled         false     master switch; env SESSION_MASTER_HELPER_LLM=0|off forces it off, 1|on forces it on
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
  ipv4_only       false     resolve the server's host name over IPv4 only (AF_INET, no fallback; an unresolvable name = unreachable).
                            Default: IPv4 first, AF_UNSPEC when the name has no IPv4 address; the address is cached per process and the
                            original Host header is kept. Avoids the ~5 s IPv6 lookup wait of mDNS names (NAME.local) on macOS.

Endpoints: POST /api/chat (falls back to /api/generate when the server has no chat endpoint), POST /api/embed (falls back to the
older /api/embeddings), GET /api/tags for `helper status`. Files in the state folder: helper-llm.jsonl (timing and counts only,
never prompts, queries or answers), helper-llm-down.json (skip marker), helper-llm.lock (the one running request),
helper-embed.sqlite (embedding cache keyed by model and text hash).

  master.py helper status [--json]                                   configuration, reachability, installed models, latencies
  master.py helper ask [--model M] [--timeout S] [--system TEXT] [--json] PROMPT|-   one chat answer (- reads the prompt from stdin)
  master.py helper index [--docs] [--code] [--limit N]               embed every doc section / code symbol into the cache
"""
import array
import hashlib
import importlib.util
import json
import math
import os
import re
import sqlite3
import sys
import time

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = "helper-llm.jsonl"
DOWN_FILE = "helper-llm-down.json"
LOCK_FILE = "helper-llm.lock"
EMBED_DB = "helper-embed.sqlite"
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
}
_NUMBERS = ("timeout", "search_timeout", "connect_timeout", "down_ttl")
_STRINGS = ("model", "embed_model")
_PROVIDERS = []


class HelperError(Exception):
	"""A helper request failed; the message is a short reason for logs and fallback notes (never prompt text)."""


def _providers():
	"""Return providers.py next to this file (loaded once, without writing bytecode), or None when it cannot be loaded."""
	if not _PROVIDERS:
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = importlib.util.spec_from_file_location("session_master_providers_helper", os.path.join(KIT_DIR, "providers.py"))
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
			_PROVIDERS.append(mod)
		except Exception:
			_PROVIDERS.append(None)
		finally:
			sys.dont_write_bytecode = prev
	return _PROVIDERS[0]


def helper_config(config):
	"""Return the "helper_llm" settings of the kit CONFIG merged over DEFAULTS, with the env switch applied.

	A bare boolean is short for {"enabled": BOOL}. Values of the wrong type keep their default. SESSION_MASTER_HELPER_LLM=0/off/false
	forces enabled off and 1/on/true forces it on (a model is still needed for any request).
	"""
	raw = config.get("helper_llm") if isinstance(config, dict) else None
	if isinstance(raw, bool):
		raw = {"enabled": raw}
	cfg = dict(DEFAULTS)
	cfg["options"] = dict(DEFAULTS["options"])
	if isinstance(raw, dict):
		for k, v in raw.items():
			if k not in DEFAULTS:
				continue
			if k in ("enabled", "search", "ipv4_only"):
				if isinstance(v, bool):
					cfg[k] = v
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
			else:
				cfg[k] = v
	env = (os.environ.get("SESSION_MASTER_HELPER_LLM") or "").strip().lower()
	if env in ("0", "off", "false", "no"):
		cfg["enabled"] = False
	elif env in ("1", "on", "true", "yes"):
		cfg["enabled"] = True
	return cfg


def base_url(cfg):
	"""Return the server's base URL: cfg host, else the kit's Ollama host setting, else http://127.0.0.1:11434."""
	P = _providers()
	if P is not None:
		return P.ollama_base_url(cfg.get("host")) if cfg.get("host") else P.ollama_base_url()
	return (cfg.get("host") or "http://127.0.0.1:11434").rstrip("/")


def state_dir(project, config):
	"""Return the kit state folder of PROJECT: $SESSION_MASTER_DIR (or a provider alias), else config "state_dir", else the default."""
	for k in ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR"):
		v = os.environ.get(k)
		if v:
			return os.path.abspath(os.path.expanduser(v))
	sd = config.get("state_dir") if isinstance(config, dict) else None
	if isinstance(sd, str) and sd:
		return os.path.join(project, os.path.expanduser(sd))
	return os.path.expanduser("~/.cache/claude-master/" + os.path.basename(os.path.abspath(project)))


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
	token = "%d-%.6f" % (os.getpid(), time.time())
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
				os.replace(path, stale)
			except OSError:
				return None
			if not _lock_expired(stale):
				try:
					os.link(stale, path)
				except OSError:
					pass
				try:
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
		with open(path, "a", encoding="utf-8") as f:
			f.write(json.dumps(rec, separators=(",", ":")) + "\n")
		if os.path.getsize(path) > LOG_MAX_BYTES:
			with open(path, encoding="utf-8", errors="replace") as f:
				tail = f.readlines()[-1000:]
			tmp = "%s.%d.tmp" % (path, os.getpid())
			with open(tmp, "w", encoding="utf-8") as f:
				f.writelines(tail)
			os.replace(tmp, path)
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


def list_models(cfg, timeout=5.0):
	"""Return the model names the server reports in GET /api/tags; raise HelperError when it does not answer."""
	d = _http("GET", "/api/tags", cfg, timeout=timeout)
	out = []
	for m in (d.get("models") if isinstance(d, dict) else None) or []:
		nm = m.get("name") or m.get("model") if isinstance(m, dict) else None
		if isinstance(nm, str) and nm and nm not in out:
			out.append(nm)
	return out


def _gen_extra(cfg):
	"""Return the optional request fields shared by chat and generate (options, keep_alive, think)."""
	extra = {"options": dict(cfg.get("options") or {})}
	if cfg.get("keep_alive") is not None:
		extra["keep_alive"] = cfg["keep_alive"]
	if cfg.get("think") is not None:
		extra["think"] = cfg["think"]
	return extra


def chat(cfg, prompt, system=None, model=None, timeout=None):
	"""Return the model's answer text for PROMPT via /api/chat (or /api/generate on servers without it); raise HelperError.

	Thinking output of reasoning models (the separate "thinking" field) is dropped; only the answer text is returned.
	"""
	model = model or cfg.get("model")
	if not model:
		raise HelperError("no model configured (helper_llm.model)")
	timeout = float(timeout or cfg["timeout"])
	msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
	payload = dict(_gen_extra(cfg), model=model, messages=msgs, stream=False)
	try:
		d = _http("POST", "/api/chat", cfg, payload, timeout)
		msg = d.get("message") if isinstance(d, dict) else None
		text = msg.get("content") if isinstance(msg, dict) else None
	except HelperError as ex:
		if not str(ex).startswith("404") or "model" in str(ex).lower():
			raise
		payload = dict(_gen_extra(cfg), model=model, prompt=prompt, stream=False)
		if system:
			payload["system"] = system
		d = _http("POST", "/api/generate", cfg, payload, timeout)
		text = d.get("response") if isinstance(d, dict) else None
	if not isinstance(text, str):
		raise HelperError("answer has no text")
	return text.strip()


def embed(cfg, texts, model=None, timeout=10.0):
	"""Return one embedding vector (list of floats) per text of TEXTS via /api/embed (or the older /api/embeddings); raise HelperError."""
	model = model or cfg.get("embed_model")
	if not model:
		raise HelperError("no embedding model configured (helper_llm.embed_model)")
	deadline = time.monotonic() + float(timeout)
	try:
		d = _http("POST", "/api/embed", cfg, {"model": model, "input": list(texts)}, timeout)
		vecs = d.get("embeddings") if isinstance(d, dict) else None
	except HelperError as ex:
		if not str(ex).startswith("404") or "model" in str(ex).lower():
			raise
		vecs = []
		for t in texts:
			left = deadline - time.monotonic()
			if left <= 0:
				raise HelperError("timeout")
			d = _http("POST", "/api/embeddings", cfg, {"model": model, "prompt": t}, left)
			vecs.append(d.get("embedding") if isinstance(d, dict) else None)
	if not isinstance(vecs, list) or len(vecs) != len(texts) or not all(isinstance(v, list) and v for v in vecs):
		raise HelperError("embedding answer has the wrong shape")
	return [[float(x) for x in v] for v in vecs]


# ---- embedding cache -----------------------------------------------------------------------------------------------

def _embed_db(state):
	"""Open (and create) the embedding cache <state>/helper-embed.sqlite."""
	os.makedirs(state, exist_ok=True)
	c = sqlite3.connect(os.path.join(state, EMBED_DB), timeout=10)
	c.execute("pragma journal_mode=wal")
	c.execute("create table if not exists emb(key text primary key, model text, dim int, vec blob, ts real)")
	return c


def _key(model, text):
	"""Return the cache key of TEXT embedded by MODEL (sha1 of both)."""
	return hashlib.sha1((model + "\0" + text).encode("utf-8", "replace")).hexdigest()


def cached_embeddings(cfg, state, texts, deadline, batch=16):
	"""Return one vector per text of TEXTS, from the cache or embedded now (new ones are stored); raise HelperError.

	DEADLINE is a time.monotonic() value; past it the remaining texts are not sent and HelperError("timeout") is raised.
	"""
	model = cfg["embed_model"]
	keys = [_key(model, t) for t in texts]
	out = {}
	c = _embed_db(state)
	try:
		for i in range(0, len(keys), 500):
			part = keys[i:i + 500]
			for k, vec in c.execute("select key, vec from emb where key in (%s)" % ",".join("?" * len(part)), part):
				a = array.array("f")
				a.frombytes(vec)
				out[k] = list(a)
		todo = [i for i, k in enumerate(keys) if k not in out]
		for j in range(0, len(todo), batch):
			left = deadline - time.monotonic()
			if left <= 0:
				raise HelperError("timeout")
			idx = todo[j:j + batch]
			vecs = embed(cfg, [texts[i] for i in idx], timeout=left)
			for i, v in zip(idx, vecs):
				out[keys[i]] = v
				c.execute("insert or replace into emb values(?,?,?,?,?)", (keys[i], model, len(v), array.array("f", v).tobytes(), _now()))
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
	if cfg.get("model"):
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
	reason = down_reason(state, cfg)
	if reason:
		return None, "helper skipped (%s; retry after %ds)" % (reason, int(cfg["down_ttl"]))
	lock = try_lock(state, float(cfg["search_timeout"]) + 5.0)
	if not lock:
		log_event(state, "rerank", 0, False, mode=mode, tool=tool, n=len(docs), reason="busy")
		return None, "helper busy (another request is running)"
	t0 = time.monotonic()
	deadline = t0 + float(cfg["search_timeout"])
	try:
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
			answer = chat(cfg, _rerank_prompt(query, docs), system=RERANK_SYSTEM, timeout=left)
			order = parse_order(answer, len(docs))
			if order is None:
				raise HelperError("answer named no passage")
		ms = (time.monotonic() - t0) * 1000.0
		clear_down(state)
		log_event(state, "rerank", ms, True, mode=mode, tool=tool, n=len(docs))
		model = cfg["embed_model"] if mode == "embed" else cfg["model"]
		return order, "reranked by helper %s (%s, %d results, %.0f ms)" % (model, mode, len(docs), ms)
	except Exception as ex:
		ms = (time.monotonic() - t0) * 1000.0
		why = str(ex) if isinstance(ex, HelperError) else "error (%s)" % type(ex).__name__
		# A timeout of an embedding batch keeps the vectors finished so far in the cache: the next try is faster, so the helper stays up.
		if why != "answer named no passage" and not (mode == "embed" and why.startswith("timeout")):
			mark_down(state, cfg, why)
		log_event(state, "rerank", ms, False, mode=mode, tool=tool, n=len(docs), reason=why[:80])
		return None, "helper not used (%s); keyword order" % why
	finally:
		unlock(lock)


# ---- CLI (master.py helper ...) ------------------------------------------------------------------------------------

USAGE = ("usage: master.py helper status [--json]\n"
         "       master.py helper ask [--model M] [--timeout S] [--system TEXT] [--json] PROMPT|-\n"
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


def status(cfg, state, probe=True):
	"""Return the helper status: configuration, skip marker, lock, server answer (installed models) and latencies."""
	d = {"enabled": cfg["enabled"], "url": base_url(cfg), "model": cfg["model"], "embed_model": cfg["embed_model"],
	     "search": cfg["search"], "search_mode": search_mode(cfg), "timeout": cfg["timeout"], "search_timeout": cfg["search_timeout"],
	     "down": down_reason(state, cfg), "latency": latency_summary(state)}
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
	print("helper LLM: %s  server %s" % ("ENABLED" if d["enabled"] else "off (helper_llm.enabled)", d["url"]))
	for key, label in (("model", "chat model"), ("embed_model", "embedding model")):
		inst = d.get(key + "_installed")
		print("  %-16s %s%s" % (label, d[key] or "-", "" if inst is None else ("  installed" if inst else "  NOT INSTALLED")))
	print("  search rerank    %s (budget %gs)" % (d["search_mode"] or "off", d["search_timeout"]))
	if "reachable" in d:
		print("  server           %s" % (("reachable, %d model(s), /api/tags %.0f ms" % (len(d["models"]), d["tags_ms"]))
		                              if d["reachable"] else "NOT reachable: " + d.get("error", "")))
	if d["down"]:
		print("  skip marker      %s" % d["down"])
	if d["busy"]:
		print("  busy             a request is running (helper-llm.lock)")
	for op, e in sorted(d["latency"].items()):
		print("  %-16s %d call(s), %d ok, median %s ms, last %s ms" % (op, e["count"], e["ok"], e["median_ms"], e["last_ms"]))


def _index_texts(project, config, state, docs, code, limit):
	"""Return the texts `helper index` embeds: doc sections and/or code symbols from the search indexes (missing indexes skipped)."""
	rag = os.environ.get("CLAUDE_RAG_DIR") or os.path.join(state, "rag")
	texts = []
	if docs:
		p = os.path.join(rag, "docs.sqlite")
		if os.path.isfile(p):
			c = sqlite3.connect(p, timeout=10)
			try:
				texts += [doc_chunk_text(h, t) for h, t in c.execute("select heading, text from chunks order by path, l1")]
			finally:
				c.close()
		else:
			print("helper index: no doc index at %s (run doc-search.py index first)" % p)
	if code:
		cs = config.get("code_search") if isinstance(config.get("code_search"), dict) else {}
		p = os.environ.get("CODE_SEARCH_DB") or (os.path.join(project, cs["db"]) if cs.get("db") else os.path.join(rag, "code.sqlite"))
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
	cfg = helper_config(config)
	sub = args.pop(0) if args else "status"
	try:
		if sub == "status":
			as_json = "--json" in args
			args = [a for a in args if a != "--json"]
			if args:
				raise ValueError(args[0])
			d = status(cfg, state)
			if as_json:
				print(json.dumps(d, indent=1, sort_keys=True))
			else:
				_print_status(d)
			return 0
		if sub == "ask":
			model = _opt(args, "--model")
			timeout = _opt(args, "--timeout")
			system = _opt(args, "--system")
			as_json = "--json" in args
			args = [a for a in args if a != "--json"]
			if not args or any(a.startswith("--") for a in args):
				raise ValueError(args[0] if args else "PROMPT")
			prompt = sys.stdin.read() if args == ["-"] else " ".join(args)
			if not cfg["enabled"]:
				sys.stderr.write("helper ask: the helper LLM is off (set \"helper_llm\": {\"enabled\": true, \"model\": ...})\n")
				return 3
			lock = try_lock(state, float(timeout or cfg["timeout"]) + 5.0)
			if not lock:
				sys.stderr.write("helper ask: another helper request is running; try again later\n")
				return 3
			t0 = time.monotonic()
			try:
				check_reachable(cfg)
				text = chat(cfg, prompt, system=system, model=model, timeout=float(timeout) if timeout else None)
			except HelperError as ex:
				log_event(state, "ask", (time.monotonic() - t0) * 1000.0, False, reason=str(ex)[:80])
				sys.stderr.write("helper ask: %s\n" % ex)
				return 3
			finally:
				unlock(lock)
			ms = (time.monotonic() - t0) * 1000.0
			clear_down(state)
			log_event(state, "ask", ms, True)
			if as_json:
				print(json.dumps({"model": model or cfg["model"], "ms": round(ms, 1), "text": text}))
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
			print("helper index: %d text(s) embedded or cached with %s in %.1f s -> %s" % (len(texts), cfg["embed_model"], ms / 1000.0,
			      os.path.join(state, EMBED_DB)))
			return 0
		raise ValueError(sub)
	except ValueError as ex:
		sys.stderr.write(USAGE + "  missing or wrong: %s\n" % ex)
		return 2
