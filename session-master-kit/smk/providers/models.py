"""Model names of the providers: tiers, families, rates and the premium tier."""
import json
import os
import re
import sys

from smk.base import platform_compat as PC, versions
from smk.base.errors import KitError
from .detection import env_provider_hint
from .files import copy_damaged, write_atomic
from .registry import DEFAULT_MODEL_TIERS, DEFAULT_PROVIDER, iter_providers, provider, providers


# ---- Model Tiering ----

def saved_settings(state, config, *, path=None):
	"""Use the same local dashboard overrides in CLI and context hooks."""
	base = config.get("general_settings") if isinstance(config, dict) else None
	settings = dict(base) if isinstance(base, dict) else {}
	try:
		with open(path or os.path.join(state, "general-settings.json"), encoding="utf-8") as f:
			data = versions.loads(f.read())
		if isinstance(data, dict) and "schema" in data:
			versions.check_version(data)
			del data["schema"]
		if isinstance(data, dict):
			if isinstance(settings.get("agent_launch_modes"), dict) and isinstance(data.get("agent_launch_modes"), dict):
				data["agent_launch_modes"] = merge_launch_modes(settings["agent_launch_modes"], data["agent_launch_modes"])
			settings.update(data)
		else:
			settings["self_compaction"] = False
	except FileNotFoundError:
		pass
	except KitError as ex:
		print(f"Cannot use general-settings.json: {ex}", file=sys.stderr)
		settings["self_compaction"] = False
	except (OSError, ValueError):
		settings["self_compaction"] = False	# a saved off may stand in a file that cannot be read
	return settings


def read_or_keep(path):
	"""Return (saved settings, new name of a damaged file or None) of PATH: the read step of every writer, under the file's lock.

	A missing file is {}. A damaged one (bad JSON, no object) is copied aside and then replaced by the saved off, so that no later
	write loses it. Raises OSError where the file cannot be read, copied or replaced; it then stays."""
	try:
		with open(path, encoding="utf-8") as f:
			data = versions.loads(f.read())
		if isinstance(data, dict) and "schema" in data:
			versions.check_version(data)
			del data["schema"]
		if isinstance(data, dict):
			return data, None
	except FileNotFoundError:
		return {}, None
	except ValueError:
		pass
	aside = copy_damaged(path)
	if not aside:
		raise OSError("%s is damaged and cannot be copied aside" % path)
	doc = {"self_compaction": False}
	write_atomic(path, json.dumps(dict(doc, schema=1)))
	return doc, aside


def update_saved_settings(state, change):
	"""Locked rewrite of the saved settings of STATE with CHANGE(doc), starting from read_or_keep."""
	path = os.path.join(state, "general-settings.json")
	with PC.state_files().locked(path):
		write_atomic(path, json.dumps(dict(change(read_or_keep(path)[0]), schema=1), indent=2))


def self_compaction_on(settings):
	"""True without a saved "self_compaction" and for the boolean true: any other saved value counts as off."""
	return settings.get("self_compaction", True) is True


SAFETY_NET_MINUTES = (50, 5, 55)	# default, least, most
SAFETY_NET_TOKENS = (150000, 100000)	# default, least; the most is the master's hard limit


def safety_net_least(hard=None):
	"""The smallest number of tokens "Safety-net compaction" can be set to: 100,000, or the hard limit HARD when that is lower."""
	return min(SAFETY_NET_TOKENS[1], hard) if hard else SAFETY_NET_TOKENS[1]


def safety_net(settings, hard=None):
	"""Return (switch, minutes, tokens) of "Safety-net compaction": on without a saved value, else only for the boolean
	true; the minutes are a number held within 5 to 55, and 50 for anything else. The tokens are the smallest context compacted:
	150,000 without a whole number, never below safety_net_least(HARD) nor above HARD (when given)."""
	default, least, most = SAFETY_NET_MINUTES
	minutes = settings.get("safety_net_compaction_minutes", default)
	if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes != minutes:
		minutes = default
	size = SAFETY_NET_TOKENS[0]
	tokens = settings.get("safety_net_compaction_tokens", size)
	if type(tokens) is not int:
		tokens = size
	tokens = max(safety_net_least(hard), min(tokens, hard) if hard else tokens)
	return settings.get("safety_net_compaction", True) is True, int(min(most, max(least, minutes))), tokens


AGENT_LAUNCH_MODES = ("auto", "native_fresh", "native_inherited", "process")


AGENT_LENGTHS = ("short", "long")
# Jobs of these kinds only read or write a little text; every other kind, and an unknown one, is long.
SHORT_KINDS = frozenset(("lookup", "summary", "sweep", "text", "translate"))


def job_length(length, kind):
	"""Return (length of a job, why): LENGTH when given, else by KIND (one kind or a comma list); in doubt long."""
	if length:
		if length not in AGENT_LENGTHS:
			raise ValueError("--length must be short or long")
		return length, "--length"
	kinds = [word.strip().lower() for word in (kind or "").split(",") if word.strip()]
	return ("short" if kinds and SHORT_KINDS.issuperset(kinds) else "long"), f"kind {','.join(kinds) or 'unknown'}"


def _per_length(value):
	"""A saved launch value as {length: mode}: a single mode counts for both lengths."""
	return value if isinstance(value, dict) else dict.fromkeys(AGENT_LENGTHS, value)


def merge_launch_modes(base, over):
	"""BASE with the providers of OVER; a value that names one length keeps the other length of BASE."""
	merged = dict(base) if isinstance(base, dict) else {}	# a hand-edited value may be no object
	for pid, value in over.items():
		merged[pid] = {**_per_length(merged[pid]), **value} if isinstance(value, dict) and pid in merged else value
	return merged


def agent_launch_mode(provider, settings, length="long"):
	"""Return this project's preference for jobs of LENGTH. The current host determines whether it can honor it."""
	modes = settings.get("agent_launch_modes")
	mode = _per_length(modes.get(provider) if isinstance(modes, dict) else None).get(length)
	if mode in AGENT_LAUNCH_MODES:
		return mode
	if provider == "gpt":
		return "native_fresh" if length == "short" else "process"
	return "process" if provider in ("claude", "copilot") else "auto"


def agent_launch_modes(provider, settings):
	"""Return {length: mode} of PROVIDER."""
	return {length: agent_launch_mode(provider, settings, length) for length in AGENT_LENGTHS}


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
