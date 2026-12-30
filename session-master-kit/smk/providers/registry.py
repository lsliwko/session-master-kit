"""The provider registry: the ordered provider ids, the provider objects loaded from smk/providers/<id>.py, and the tables built from them."""
import os
import sys

from .compat import adapter, extension, legacy_base
from .view import KIT_DIR, View, loader


# ---- Provider registry: every provider-specific constant and function lives in smk/providers/<name>.py ----
# Each provider file defines a subclass of Provider (smk/providers/base.py: the whole interface, every member with a documented default)
# and ends with `PROVIDER = <Class>()`. This module is the registry: PROVIDERS is the ordered list of built-in provider ids (registering
# a provider = adding its id here), provider(name) returns the provider object (None for an unknown or plugin provider: the generic
# functions below then fall back to neutral defaults), and the tables below (PROVIDER_METADATA, DEFAULT_MODEL_TIERS, DEFAULT_PRICING,
# ...) are built from the providers. Callers use these functions and the provider objects' interface, never a provider id.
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
	"kimi",
	"ollama",
)
DEFAULT_PROVIDER = PROVIDERS[0]	# the provider assumed when nothing names one; its first hook protocol is the default wire format

PROVIDER_DIR = os.path.join(KIT_DIR, "providers")	# public path of the compatibility entries and legacy extensions


def _exec_file(mod_name, path):
	"""Run a legacy extension with its kit's base import scoped to this file."""
	import importlib.util
	spec = loader().spec(mod_name, path)
	mod = importlib.util.module_from_spec(spec)
	mod.__legacy_package__ = __package__
	base = sys.modules.get("smk_provider_base:" + KIT_DIR)
	if base is not None:
		legacy_base(mod, base)
	spec.loader.exec_module(mod)
	real = getattr(mod, "__adapter__", mod)
	if real is not mod and getattr(mod, "PROVIDER", None) is not getattr(real, "PROVIDER", None):
		real.PROVIDER = mod.PROVIDER	# an extension replaced the instance after importing it
	return real


def _load_providers():
	"""Bind one instance per registered adapter. A missing or invalid adapter keeps the neutral fallback."""
	try:
		from . import base
	except Exception:
		return {}	# a trimmed kit
	sys.modules["smk_provider_base:" + KIT_DIR] = base
	out, view = {}, View()
	for name in PROVIDERS:
		try:
			path = os.path.join(PROVIDER_DIR, name + ".py")
			key = __package__ + "." + name
			if key in sys.modules:
				mod = sys.modules[key]
			elif extension(path, name):
				# Old installations can replace the starter or extend it after the import.
				mod = _exec_file("smk_provider_" + name, path)
				if key not in sys.modules:
					sys.modules[key] = mod
					setattr(sys.modules[__package__], name, mod)
			else:
				mod = adapter(__package__, name)
			prov = mod.PROVIDER
		except Exception:
			continue
		if isinstance(prov, base.Provider) and prov.NAME == name:
			prov.bind(view)
			out[name] = prov
	return out


PROVIDER_INSTANCES = _load_providers()


def provider(name):
	"""Return the provider object of the id NAME, or None for an unknown or plugin provider."""
	return PROVIDER_INSTANCES.get(name)


_provider_obj = provider	# for functions whose `provider` parameter (a provider id) hides provider()


def iter_providers(enabled=None):
	"""Yield the registered provider objects in registration (PROVIDERS) order; ENABLED (ids, e.g. the "enabled_providers" setting)
	keeps only those. The one way kit code walks the providers: a new smk/providers/<id>.py + its id in PROVIDERS shows up everywhere."""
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
	"""Return the PROVIDER_METADATA entry of one provider.

	A sub-agent command the provider looks up (a property) is left out: the table is filled at import and the lookup reads PATH.
	Callers read SUBAGENT_CLI from the provider.
	"""
	meta = {"label": prov.LABEL or prov.NAME, "hooks_file": prov.HOOKS_FILE, "bins": tuple(prov.BINS), "bin_dirs": tuple(prov.BIN_DIRS), "dirs": tuple(prov.DIRS),
	        "envs": tuple(prov.ENVS)}
	if not isinstance(getattr(type(prov), "SUBAGENT_CLI", None), property) and prov.SUBAGENT_CLI:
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


DEFAULT_MODEL_TIERS = {p.NAME: dict(p.TIERS) for p in providers() if p.TIERS}

# Approximate USD per 1M tokens (input, cache_read, cache_creation, output). Override via config "pricing".
DEFAULT_PRICING = {k: v for p in providers() for k, v in p.PRICING.items()}
DEFAULT_PRICING_1H_WRITE = {k: v for p in providers() for k, v in p.PRICING_1H_WRITE.items()}

# Canonical tool-name mapping across providers -> Claude-style canonical names used by hooks & activity rules
_TOOL_ALIASES = {k: v for p in providers() for k, v in p.TOOL_ALIASES.items()}
_COMMAND_TOOLS = tuple(t for p in providers() for t in p.COMMAND_TOOLS)	# hook tool names whose arguments hold the shell command
_FILE_TOOLS = tuple(t for p in providers() for t in p.FILE_TOOLS)	# hook tool names whose arguments hold a file path


DEFAULT_EXEMPT_AGENT_TYPES = tuple(t for p in providers() for t in p.EXEMPT_AGENT_TYPES)
