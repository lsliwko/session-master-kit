"""One hard context limit per provider and role, pricing and guard events."""
import hashlib
import json
import os
import re
import sys
import time
from functools import lru_cache

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from .detection import env_provider_hint
from .files import safe_float, safe_int
from .models import infer_provider_from_model
from .registry import DEFAULT_PRICING, DEFAULT_PRICING_1H_WRITE, DEFAULT_PROVIDER, provider, providers
from .transcripts import provider_of_transcript
from .view import KIT_DIR, View, loader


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


ROLES = ("master", "agent", "research", "review")	# the master session, a sub-agent, one on deep research, a review agent
EXPLICIT_REASONS = ("manual override", "earlier run", "largest window", "review limit")	# context limits that may widen a window
ROLE_DEFAULT = 150000	# hard limit of every role where nothing is set; the same for every provider and model, old and future
HOST_MARGIN = 34000	# host compaction window = hard limit + HOST_MARGIN, so the kit's one reminder comes before the host compacts
MIN_CONTEXT_LIMIT = 20000	# smallest per-task limit a provider without its own minimum accepts
AGENT_CAP = ROLE_DEFAULT	# older name of the sub-agent default
AGENT_CAP_ROOM = HOST_MARGIN	# older name of the room a limit keeps below a known model window
BRIEF_CONTEXT_LINE = re.compile(r"(?m)^[ \t]*CONTEXT: ([\d,]+) tokens \(([^\r\n]*)\)\.[ \t]*\r?$")
_ROLE_KEYS = {"master": "master_context", "agent": "agent_context", "research": "research_context", "review": "review_context"}
_ROLE_ENV = {"master": "MAIN_CONTEXT_HARD", "agent": "CONTEXT_CAP_TOKENS", "research": "CONTEXT_CAP_TOKENS", "review": "CONTEXT_CAP_TOKENS"}
_LEFTOVER = (	# (where, key, why it is gone): read nowhere any more; named once by leftover_limit_keys()
	("main_context", "soft", "soft limits were removed: one reminder at the hard limit"),
	("main_context", "by_model", "per-model limits were removed: one limit per provider and role"),
	("context_cap", "by_model", "per-model limits were removed: one limit per provider and role"),
	("context_cap", "max_agent_tokens", "the model window caps every limit"),
	("precompact_guard", "soft", "soft limits were removed: the guard uses the hard limit"),
	("context_tuning", "soft_ratio", "soft limits were removed"),
	("context_tuning", "min_hard_limit", "the tuning takes its bounds from the measured start context and the model window"),
	("context_tuning", "max_hard_limit", "the tuning takes its bounds from the measured start context and the model window"),
	("context_tuning", "compact_buffer", "the host compacts at the limit + %d" % HOST_MARGIN),
)


def _model_window(model, config=None, provider=None):
	"""Return the context window of MODEL (config context_tuning.model_windows, then what the host of PROVIDER lists for the model, then
	the provider tables), or None when unknown."""
	tuning = _context_tuning_module() if model else None
	if tuning is None:
		return None
	try:
		section = (config or {}).get("context_tuning")
		configured = section.get("model_windows") if isinstance(section, dict) else None
		if not (isinstance(configured, dict) and any(str(key).lower() in str(model).lower() for key in configured)):
			listed = _window_limits(provider, model)[0]
			if listed:
				return listed
		return tuning.model_window(model, tuning.tune_config(config or {})["model_windows"])
	except Exception:
		return None


def _window_limits(provider, model):
	"""Return (default window, possible window) as the host of PROVIDER lists them for MODEL, else (None, None)."""
	owner = _owner(provider)
	return owner.model_window_limits(model) if owner is not None and model else (None, None)


def _wide(provider, model, config=None):
	"""Return (default window, possible window, highest limit) when a job of MODEL can start with a window above its default, else None.

	The highest limit keeps HOST_MARGIN below the latest point at which the host compacts in the possible window."""
	possible = _window_limits(provider, model)[1]
	window = _model_window(model, config, provider) if possible else None
	if not window or possible <= window:
		return None
	return window, possible, _owner(provider).compaction_ceiling(possible) - HOST_MARGIN


def narrow_derived_limit(provider, model, config, limit):
	"""Return LIMIT, inside the default window when nobody asked for more: a research or estimated limit of another model never widens
	the window."""
	wide = _wide(provider, model, config) if limit else None
	if wide and limit["tokens"] > wide[0] and not limit["reason"].startswith(EXPLICIT_REASONS):
		return dict(limit, tokens=wide[0] - HOST_MARGIN)
	return limit


def _rule(settings, provider):
	"""Return the dashboard's provider_rules.<PROVIDER> mapping of SETTINGS, else {}."""
	rules = (settings or {}).get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	return rule if isinstance(rule, dict) else {}


def _config_value(config, provider, role):
	"""Return the provider-wide limit of ROLE in the config file (main_context.hard / context_cap.tokens, by_provider first), or 0."""
	section, key = ("main_context", "hard") if role == "master" else ("context_cap", "tokens")
	cfg = config.get(section) if isinstance(config, dict) else None
	if not isinstance(cfg, dict):
		return 0
	own = resolve_provider_limits(cfg, provider=provider)
	return safe_int(own.get(key), 0)


def _cap(tokens, window):
	"""TOKENS, at most WINDOW - HOST_MARGIN when the window is known; a window below twice the margin keeps half of itself."""
	return min(tokens, max(window - HOST_MARGIN, window // 2)) if window else tokens


def _capped(value, source, window):
	"""Return the role_limit() result of the wanted VALUE; `wanted` is in it only when the model window lowered the value."""
	tokens = _cap(value, window)
	return dict({"tokens": tokens, "source": source, "window": window}, **({"wanted": value} if tokens < value else {}))


def _review_limit(provider, config, rule, model, window):
	"""role_limit() of a review: provider_rules.<provider>.review_context, else context_cap.review of the config file, else "max" =
	the largest window MODEL can have, also above the host's default one."""
	wide = _wide(provider, model, config)
	cfg = config.get("context_cap") if isinstance(config, dict) else None
	configured = resolve_provider_limits(cfg, provider=provider).get("review") if isinstance(cfg, dict) else None
	for value, source in ((rule.get("review_context"), "set"), (configured, "config")):
		if value == "max":
			break
		if type(value) is int and value > 0:
			return _capped(value, source, wide[2] + HOST_MARGIN if wide else window)
	if wide:
		return {"tokens": wide[2], "source": "max", "window": window}
	if window and window > 2 * HOST_MARGIN:
		return {"tokens": window - HOST_MARGIN, "source": "max", "window": window}
	got = role_limit(provider, "agent", config, {"provider_rules": {provider: rule}}, model)
	return dict(got, source="max (window unknown: sub-agent limit)")


def review_window(provider, model, config=None):
	"""The largest window MODEL of PROVIDER can have, 0 when unknown."""
	wide = _wide(provider, model, config)
	return (wide[1] if wide else _model_window(model, config, provider)) or 0


def context_bounds(provider, config=None):
	"""Return (lowest, highest) context limit of the master and sub-agent roles of PROVIDER: MIN_CONTEXT_LIMIT and the largest
	model window of the provider (of all providers when it names none), with the configured windows."""
	tuning = _context_tuning_module()
	owner = _owner(provider)
	windows = list((getattr(owner, "MODEL_WINDOWS", None) or (tuning.default_model_windows() if tuning else {})).values())
	windows += list(tuning.tune_config(config or {})["model_windows"].values()) if tuning else []
	return MIN_CONTEXT_LIMIT, max([safe_int(w, 0) for w in windows] + [MIN_CONTEXT_LIMIT])


def _in_bounds(value, provider, config):
	"""True when the saved VALUE is a usable master or sub-agent limit of PROVIDER."""
	low, high = context_bounds(provider, config)
	return type(value) is int and low <= value <= high


def ignored_limits(config, settings):
	"""Return one line per saved master or sub-agent limit that is outside context_bounds() and therefore not used."""
	rules = (settings or {}).get("provider_rules")
	found = [("provider_rules.%s.%s_context" % (pid, role), pid, rule[role + "_context"])
	         for pid, rule in sorted(rules.items()) if isinstance(rule, dict)
	         for role in ("master", "agent") if rule.get(role + "_context") is not None] if isinstance(rules, dict) else []
	for role, section, key in (("master", "main_context", "hard"), ("agent", "context_cap", "tokens")):
		cfg = config.get(section) if isinstance(config, dict) else None
		if isinstance(cfg, dict):
			by = cfg.get("by_provider") if isinstance(cfg.get("by_provider"), dict) else {}
			if key in cfg:
				found.append(("%s.%s" % (section, key), DEFAULT_PROVIDER, cfg[key]))
			found += [("%s.by_provider.%s.%s" % (section, pid, key), pid, sub[key]) for pid, sub in sorted(by.items()) if isinstance(sub, dict) and key in sub]
	return ["%s %s is not used: it must be a whole number of tokens from %s to %s" % ((where, str(value)[:40]) + tuple(format(n, ",") for n in context_bounds(pid, config)))
	        for where, pid, value in found if not _in_bounds(value, pid, config)]


def role_limit(provider, role, config, settings, model=None, override=None):
	"""Return {"tokens", "source", "window"}: the one hard context limit of ROLE (master | agent | research | review) of PROVIDER for MODEL.

	Highest priority first: the environment (MAIN_CONTEXT_HARD for the master, CONTEXT_CAP_TOKENS for sub-agents), the per-task
	OVERRIDE (a token count, or "research" = the research limit; sub-agent roles only), provider_rules.<provider>.research_context
	(research; unset or "max" = the model window - HOST_MARGIN), provider_rules.<provider>.master_context / agent_context, the config
	file (main_context.hard / context_cap.tokens), ROLE_DEFAULT. Every value is valid for all models of the provider; the model's
	window (when known) caps it at window - HOST_MARGIN; a lowered value is returned as `wanted`. SOURCE: env, override,
	override (research), set, config, max, default.
	"""
	role = role if role in ROLES else "agent"
	window = _model_window(model, config, provider)
	env = safe_int(os.environ.get(_ROLE_ENV[role]), 0)
	if env > 0:
		return {"tokens": env, "source": "env", "window": window}
	if role != "master" and override == "research":
		got = role_limit(provider, "research", config, settings, model)
		return dict(got, source="override (research)")
	if role != "master" and type(override) is int and override > 0:
		wide = _wide(provider, model, config) if window and override > window else None
		return _capped(override, "override", wide[2] + HOST_MARGIN if wide else window)
	rule = _rule(settings, provider)
	if role == "review":
		return _review_limit(provider, config, rule, model, window)
	if role == "research":
		value = rule.get("research_context", "max")
		if type(value) is int and value > 0:
			return _capped(value, "set", window)
		if window and window > 2 * HOST_MARGIN:
			return {"tokens": window - HOST_MARGIN, "source": "max", "window": window}
		got = role_limit(provider, "agent", config, settings, model)
		return dict(got, source="max (window unknown: sub-agent limit)")
	value = rule.get(_ROLE_KEYS[role])
	if _in_bounds(value, provider, config):
		return _capped(value, "set", window)
	value = _config_value(config, provider, role)
	if _in_bounds(value, provider, config):
		return _capped(value, "config", window)
	return _capped(ROLE_DEFAULT, "default", window)


def host_window(provider, limit, model=None, config=None):
	"""Return the host compaction window for the hard LIMIT (LIMIT + HOST_MARGIN, at most the model window), or None when the
	provider has no compaction setting the kit knows."""
	owner = _owner(provider)
	if owner is None or not getattr(owner, "COMPACT_SETTING", ""):
		return None
	window = _model_window(model, config, provider)
	value = int(limit) + HOST_MARGIN
	return min(value, window) if window else value


def agent_host_args(provider, limit, model=None):
	"""Return the start arguments that make a PROVIDER sub-agent compact after its hard LIMIT ([] without a per-run setting)."""
	owner = _owner(provider)
	return owner.agent_compact_args(limit, model) if owner is not None else []


def min_context_limit(provider):
	"""Return the smallest per-task limit PROVIDER accepts (Provider.MIN_CONTEXT_LIMIT, else MIN_CONTEXT_LIMIT)."""
	owner = _owner(provider)
	return safe_int(getattr(owner, "MIN_CONTEXT_LIMIT", 0), 0) or MIN_CONTEXT_LIMIT


def parse_context_limit(value, provider, model=None, config=None, settings=None):
	"""Return (tokens, reason) for a per-task --context-limit VALUE: a token count, `research`, `max` or `max-window`.

	`max` is the default window of the model; `max-window`, or a count above the default window, asks for more where the host allows
	it. Raises ValueError with the allowed range when VALUE is no positive count, is below the provider minimum or above the window.
	"""
	text = str(value or "").strip().lower().replace(",", "").replace("_", "")
	window = _model_window(model, config, provider)
	wide = _wide(provider, model, config)
	high = wide[1] if wide else window
	low = min_context_limit(provider)
	allowed = "allowed: %s to %s tokens, `research`, `max` or `max-window`" % (format(low, ","), format(high, ",") if high else "the model window")
	if text == "max-window":
		if wide:
			return wide[2], "manual override"
		text = "max"
	if text in ("research", "max"):
		got = role_limit(provider, "research", config or {}, settings or {}, model) if text == "research" else None
		if got is None:
			tokens = _cap(window, window) if window else role_limit(provider, "agent", config or {}, settings or {}, model)["tokens"]
			return tokens, "model maximum"
		return got["tokens"], "research limit"
	tokens = safe_int(text, 0) if re.fullmatch(r"[0-9]+", text) else 0
	if tokens <= 0 or tokens < low or (high and tokens > high):
		raise ValueError("--context-limit %s: %s" % (value, allowed))
	if wide and tokens > max(window, wide[2]):
		return wide[2], "manual override, bounded from %s tokens" % format(tokens, ",")
	return tokens, "manual override"


def requires_context_limit(provider, model, settings=None, config=None):
	"""Return (required, tier, hint): jobs on a top or deep model must name their context limit; an unknown model counts as mid."""
	tuning = _context_tuning_module()
	from .models import model_tiers
	try:
		tier = tuning.model_tier(model, provider, model_tiers(config or {}, settings or {})) if tuning is not None and model else "default"
	except Exception:
		tier = "default"
	if tier in ("top", "deep"):
		return True, tier, ""
	if tier in ("mid", "light"):
		return False, tier, ""
	return False, "mid", "model %s has no known tier: treated as mid (no --context-limit needed)" % (model or "?")


def context_limit_missing(provider, model, tier):
	"""The one refusal line when a top/deep job names no context limit."""
	return ("--context-limit is required for %s models (%s %s): add e.g. --context-limit 150000, or --context-limit research for "
	        "the deep-research limit" % (tier, provider, model))


def leftover_limit_keys(config, settings):
	"""Return one line per limit key that is set but read nowhere any more (soft and per-model limits), else []."""
	out = []
	for section, key, why in _LEFTOVER:
		cfg = config.get(section) if isinstance(config, dict) else None
		subs = [cfg] + list((cfg.get("by_provider") or {}).values()) if isinstance(cfg, dict) and isinstance(cfg.get("by_provider"), dict) else [cfg]
		if any(isinstance(c, dict) and key in c for c in subs):
			out.append("%s.%s is ignored: %s" % (section, key, why))
	rules = (settings or {}).get("provider_rules")
	for pid, rule in sorted(rules.items()) if isinstance(rules, dict) else ():
		if isinstance(rule, dict) and "master_soft" in rule:
			out.append("provider_rules.%s.master_soft is ignored: soft limits were removed" % pid)
	return out


def _owner(provider):
	"""Return the Provider object of PROVIDER, or None."""
	try:
		return View().get_provider(provider) if provider else None
	except Exception:
		return None


def agent_context_ceiling(config, model=None, provider=None, asked=0):
	"""Upper bound for estimated and manual per-agent caps: the model window - HOST_MARGIN, else no bound (a large number). ASKED, a
	limit somebody named above the default window, is bounded by the wider window of the model instead."""
	window = _model_window(model, config, provider)
	wide = _wide(provider, model, config) if window and asked > window else None
	if wide:
		return wide[2]
	return _cap(window, window) if window else 10 ** 9


def brief_context_limit(text):
	"""Recover an assigned limit from the generated CONTEXT line, leaving default limits unset."""
	match = BRIEF_CONTEXT_LINE.search(text)
	if match and match[2].startswith(("manual override", "estimate: ", "research limit", "model maximum", "largest window",
	                                          "review limit (")):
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
	"""Return (context limit in tokens, strong factor) of a sub-agent of PROVIDER that runs MODEL: role_limit() of the sub-agent role,
	the assigned AGENT_CAP as the per-task override."""
	cap = config.get("context_cap") if isinstance(config, dict) else None
	lim = resolve_provider_limits(cap, provider=provider)
	factor = safe_float(lim.get("strong_factor"), 1.5)
	return role_limit(provider, "agent", config, settings, model, override=agent_cap)["tokens"], factor


def context_limits(provider, config, settings, model=None, state=None):
	"""Return the limits of PROVIDER shared by the dashboard, the CLI and the hooks: master_context, agent_context, research_context
	(tokens for MODEL, see role_limit()), their sources and task_loop_enabled. STATE is accepted for older callers and not read."""
	out = {"sources": {}}
	for role in ROLES:
		got = role_limit(provider, role, config, settings, model)
		out[_ROLE_KEYS[role]] = got["tokens"]
		out["sources"][role] = got["source"]
	out["task_loop_enabled"] = _rule(settings, provider).get("task_loop_enabled") is not False
	return out


_CONTEXT_TUNING_MODULE = []	# one-element cache: the loaded context_tuning module (or None when it cannot be loaded)


def _context_tuning_module():
	"""Load context_tuning.py from the kit folder once per process; None when it is missing or fails to load."""
	if _CONTEXT_TUNING_MODULE:
		return _CONTEXT_TUNING_MODULE[0]
	mod = None
	try:
		import importlib.util
		path = os.path.join(KIT_DIR, "context_tuning.py")
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = loader().spec("session_master_context_tuning", path)
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
			mod._REGISTRY = View()	# context_tuning reads the provider tables from this registry instead of loading another copy
		finally:
			sys.dont_write_bytecode = prev
	except Exception:
		mod = None
	_CONTEXT_TUNING_MODULE.append(mod)
	return mod


def price_day(row):
	"""The date (YYYY-MM-DD) that prices the usage ROW: its own start or time (a text or epoch seconds), else today."""
	for key in ("start", "time", "ts"):
		value = row.get(key)
		if isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\d", value):
			return value[:10]
		if isinstance(value, (int, float)) and value > 0:
			return time.strftime("%Y-%m-%d", time.localtime(value))
	return time.strftime("%Y-%m-%d")


@lru_cache(maxsize=1024)
def _default_rates(key, day):
	"""The built-in price row KEY as valid on DAY."""
	rates = DEFAULT_PRICING[key]
	for one in providers():
		if key in one.PRICING:
			rates = one.prices_on(day)[key]
	return rates


def model_rates(model, pricing_cfg=None):
	"""Return (input, cache_read, cache_creation, output) USD per 1M tokens for MODEL, or None when no price matches.

	Config "pricing" wins over DEFAULT_PRICING; the longest key contained in the model id matches. A built-in key does not price
	a Claude model id that continues it with a further version number, nor a "claude-3-" id that only names its family: that model
	has no price. In a Claude model id a dot between digits reads as a hyphen. Dated prices are those of today; estimate_usd prices a row by its own date.
	"""
	return _rates_on(model, pricing_cfg, time.strftime("%Y-%m-%d"))


def _rates_on(model, pricing_cfg, day):
	"""model_rates() with the built-in prices of DAY (YYYY-MM-DD)."""
	model = str(model or "").lower()
	rates = _config_rates(model, pricing_cfg)
	if rates is not None:
		return rates
	key = _default_price_key(model)
	return _default_rates(key, day) if key else None


def _has_price(model, pricing_cfg):
	"""True when model_rates() has a price for MODEL; a built-in key has one on every day."""
	model = str(model or "").lower()
	return _config_rates(model, pricing_cfg) is not None or _default_price_key(model) is not None


def _config_rates(model, pricing_cfg):
	"""The rates of the config "pricing" row that matches the lower-case model id MODEL, or None."""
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
	return None


def unlisted(model):
	"""True for the id of requests that the host's price list cannot price: fast mode without a listed fast price."""
	return str(model or "").lower().endswith(" [fast]")


@lru_cache(maxsize=1024)	# the model id decides alone: the built-in table is fixed for the process
def _default_price_key(model):
	"""The DEFAULT_PRICING key of the lower-case model id MODEL, or None."""
	if unlisted(model):
		return None
	if "claude" in model:
		model = re.sub(r"(?<=\d)\.(?=\d)", "-", model)
	for k in sorted(DEFAULT_PRICING.keys(), key=len, reverse=True):
		if k in model and not ("claude" in model and (re.match(r"-\d{1,2}(?!\d)", model.split(k, 1)[1])
		                                             or ("claude-3-" in model and not k[0].isdigit()))):
			return k
	return None


def write_1h_extra(model, pricing_cfg=None):
	"""USD per 1M tokens that a 1-hour cache write of MODEL costs above its cache_creation price; 0.0 when unknown.

	A config "pricing" row has no 1-hour price: it gets the built-in table's factor of a 1-hour write over the input price."""
	model = str(model or "").lower()
	rates = _config_rates(model, pricing_cfg)
	key = _default_price_key(model if rates is None else model.split(" [")[0])
	if key not in DEFAULT_PRICING_1H_WRITE:
		return 0.0
	if rates is None:
		return DEFAULT_PRICING_1H_WRITE[key] - DEFAULT_PRICING[key][2]
	return rates[0] * DEFAULT_PRICING_1H_WRITE[key] / DEFAULT_PRICING[key][0] - rates[2]


def write_1h_known(model, pricing_cfg=None):
	"""False when MODEL is priced by a config "pricing" row and the built-in table has no 1-hour factor for it."""
	model = str(model or "").lower()
	return _config_rates(model, pricing_cfg) is None or _default_price_key(model.split(" [")[0]) in DEFAULT_PRICING_1H_WRITE


def unpriced(row, pricing_cfg=None):
	"""The models of the usage ROW that have tokens and no price (its model and those of price_unlisted), else []. Free and local
	models cost 0 and are not named."""
	model = str(row.get("model") or "")
	names = [m for m in row.get("price_unlisted") or () if m != model and not _has_price(m, pricing_cfg)]
	if model in ("", "?") or model.startswith("<") or _has_price(model, pricing_cfg):
		return names
	if not any(row.get(k) for k in ("input", "cache_read", "cache_creation", "output", "fresh", "total_in")):
		return names
	host = provider(row.get("provider") or "")
	owner = provider(infer_provider_from_model(model) or "")
	if any(p and p.LOCAL_MODELS for p in (host, owner)) or any(p.is_free_model(model) for p in providers()):
		return names
	return names + [model]


def mark_unpriced(target, names, key="unpriced"):
	"""Join the model NAMES without a price into the sorted list TARGET[KEY]; without names TARGET stays as it is."""
	if names:
		target[key] = sorted(set(target.get(key) or ()) | set(names))


def usd_text(usd, names=()):
	"""USD as text, with the models NAMES that have no price; an amount of less than a cent is not shown beside them."""
	text = f"${usd:,.2f}"
	if not names:
		return text
	note = "no price: " + ", ".join(sorted(set(names)))
	return f"{text} + {note}" if usd >= 0.005 else note


def estimate_usd(row, pricing_cfg=None):
	"""Estimate USD spend for a session-stats ledger row using config 'pricing' or DEFAULT_PRICING; 0.0 when the model has no price (10.5.0)."""
	if not isinstance(row, dict):
		return 0.0
	day = price_day(row)
	rates = _rates_on(row.get("model"), pricing_cfg, day)
	listed = {**(row.get("price_unlisted") or {}), **(row.get("price_other") or {})}	# the requests of the other models
	if rates is None:	# only those with a price count; unpriced() names the rest
		return sum((_extra_on(t, m, pricing_cfg, day) for m, t in listed.items() if m != row.get("model")), 0.0)
	r_in, r_cr, r_cc, r_out = rates
	usd = ((float(row.get("input") or 0) * r_in
	         + float(row.get("cache_read") or 0) * r_cr
	         + float(row.get("cache_creation") or 0) * r_cc
	         + float(row.get("output") or 0) * r_out
	         + float(row.get("cache_creation_1h") or 0) * write_1h_extra(row.get("model"), pricing_cfg)) / 1_000_000.0)
	extras = row.get("price_extra") or {}
	if isinstance(extras, (list, tuple)):	# one request (a transcript event): its own model
		extras = {row.get("model"): extras}
	for model, extra in extras.items():
		usd += _extra_on(extra, model, pricing_cfg, day)
	for model, tokens in listed.items():	# counted above at the row's model; a model without a price adds nothing
		usd += _extra_on(tokens, model, pricing_cfg, day) - _extra_on(tokens, row.get("model"), pricing_cfg, day)
	return usd


def price_extra_usd(extra, model, pricing_cfg=None):
	"""USD of the price EXTRA of requests of MODEL: [input, cache read, cache write, output, 1-hour write] tokens at list price."""
	return _extra_on(extra, model, pricing_cfg, time.strftime("%Y-%m-%d"))


def _extra_on(extra, model, pricing_cfg, day):
	"""price_extra_usd() with the built-in prices of DAY."""
	rates = _rates_on(model, pricing_cfg, day)
	if rates is None or not isinstance(extra, (list, tuple)) or len(extra) < 5 or not all(isinstance(t, (int, float)) for t in extra):
		return 0.0
	return (sum(t * r for t, r in zip(extra, rates)) + extra[4] * write_1h_extra(model, pricing_cfg)) / 1_000_000.0


def add_price_extra(total, extra):
	"""Return the price extra TOTAL (None at first) with EXTRA added."""
	if not extra:
		return total
	return [a + b for a, b in zip(total or [0] * len(extra), extra)]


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
		from smk.base import platform_compat
		platform_compat.state_files().append_jsonl(os.path.join(state, "guard-savings.jsonl"), [row])
	except KitError as ex:
		print("Guard savings not recorded. " + str(ex), file=sys.stderr)
	except (OSError, TypeError, ValueError, AttributeError):
		pass  # Telemetry must never change the hook response.
