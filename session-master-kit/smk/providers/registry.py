"""The provider registry: the ordered provider ids, the provider objects loaded from providers/<id>.py, and the tables built from them."""
import os
import sys

from smk.providers.view import KIT_DIR, View, loader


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
	"kimi",
	"ollama",
)
DEFAULT_PROVIDER = PROVIDERS[0]	# the provider assumed when nothing names one; its first hook protocol is the default wire format

PROVIDER_DIR = os.path.join(KIT_DIR, "providers")	# providers/base.py and one providers/<id>.py per provider


def _exec_file(mod_name, path):
	"""Load the Python file PATH as a new module named MOD_NAME and return it."""
	import importlib.util
	spec = loader().spec(mod_name, path)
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
	key = "smk_provider_base:" + KIT_DIR
	prev_base = sys.modules.get("provider_base")
	try:
		try:
			base = sys.modules.get(key) or _exec_file(key, os.path.join(PROVIDER_DIR, "base.py"))
		except Exception:
			return out	# no base (a trimmed kit copy): no providers, the generic fallbacks answer
		sys.modules[key] = base
		sys.modules["provider_base"] = base
		view = View()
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
