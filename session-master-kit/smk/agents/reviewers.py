"""Which providers may run reviews: the "Use for reviews" tick of each provider (`provider_rules.<provider>.use_for_reviews` of the
general settings). Copilot joins automatic selection through that tick. A provider that is off in the Providers settings never reviews."""
import re
import sys
from smk.base.binding import for_master

SETTING = '"Use for reviews" (Model Limits)'
_LOOKS_LIKE = frozenset(("review", "recheck", "gate", "audit", "joint"))


def _home():
	"""The session's `home`, imported on use: the dashboard imports this file and has its own providers and settings."""
	from smk.session import home
	return home


def agent_providers(P=None):
	"""The providers that can run agent jobs."""
	return [p.NAME for p in (P or _home().P).iter_providers() if p.AGENT_STARTUP in ("header", "response")]


def ticked(provider, settings, config, *, explicit=False):
	"""A saved tick wins. With no saved tick, Copilot requires explicit selection."""
	rules = settings.get("provider_rules")
	rule = rules.get(provider) if isinstance(rules, dict) else None
	value = rule.get("use_for_reviews") if isinstance(rule, dict) else None
	if isinstance(value, bool):
		return value
	if provider == "copilot" and not explicit:
		return False
	reviews = config.get("reviews") if isinstance(config, dict) else None
	return provider == "gpt" or not (isinstance(reviews, dict) and reviews.get("prefer_codex") is True)


def enabled(settings, master=None, P=None):
	"""The providers the Providers settings allow: the listed ones, or the master's only."""
	P = P or _home().P
	listed = [p for p in settings.get("enabled_providers") or [] if p in P.PROVIDERS]
	if listed and not settings.get("follow_master_only", True):
		return listed
	if not master:
		from smk.session import master_lock
		master = (master_lock.read_lock() or {}).get("provider") or P.env_provider_hint()
	name = master if master in P.PROVIDERS else P.DEFAULT_PROVIDER
	return [] if P.get_provider(name).AGENT_OPT_IN else [name]


def _settings():
	home = _home()
	return home.P.saved_settings(home.STATE, home.CONFIG)


def reviewers(settings=None, config=None, master=None, P=None, *, explicit=False):
	"""-> None when unrestricted, else the enabled reviewers. Explicit selection still respects saved ticks."""
	settings = _settings() if settings is None else settings
	config = _home().CONFIG if config is None else config
	names = agent_providers(P)
	chosen = [p for p in names if ticked(p, settings, config, explicit=True)]
	if not explicit and "copilot" in chosen:
		on = enabled(settings, master, P)
		if "copilot" in on:
			return [p for p in chosen if p in on and ticked(p, settings, config)]
	if chosen == names:
		return None
	on = enabled(settings, master, P)
	return [p for p in chosen if p in on]


def ticked_providers():
	"""The ticked providers, enabled or not."""
	settings = _settings()
	return [p for p in agent_providers() if ticked(p, settings, _home().CONFIG)]


def refusal(provider, allowed):
	"""Why PROVIDER runs no review while ALLOWED are the reviewers."""
	if allowed:
		who = "reviews run only on the providers ticked %s: %s" % (SETTING, ", ".join(allowed))
	else:
		who = "no provider ticked %s is enabled in the Providers settings (ticked: %s)" % (SETTING, ", ".join(ticked_providers()) or "none")
	if provider in ticked_providers():
		return "%s; %s is off in the Providers settings" % (who, provider)
	return "%s; %s is not ticked" % (who, provider)


def check(kind, provider, model=None):
	"""ValueError when a job of KIND is a review and PROVIDER, or the provider of MODEL, may not run it."""
	from smk.base.flat import submod
	home = _home()
	from smk.agents import agent_context
	host = home.P.get_provider(provider)
	if host and host.AGENT_OPT_IN:
		settings = _settings()
		if settings.get("follow_master_only", True) or provider not in (settings.get("enabled_providers") or []):
			raise ValueError("%s: enable delegation in the Providers settings first" % provider)
	if not for_master(agent_context, submod).is_review(kind):
		return
	allowed = reviewers(explicit=True)
	if allowed is None:
		return
	if provider not in allowed:
		raise ValueError(refusal(provider, allowed))
	own = home.P.model_tiers(home.CONFIG, _settings()).get(provider, {}).values()
	other = home.P.infer_provider_from_model(model) if model and model not in own and not (host and host.AGENT_OPT_IN) else None
	if other and other not in allowed:
		raise ValueError("model %s: %s" % (model, refusal(other, allowed)))


def pick(usable=None, strict=True):
	"""-> the reviewer with the most allowance left that can run, for a review without --provider while the choice is restricted.

	USABLE(provider) -> why not, or None: the caller's own conditions. None can run: QuotaRefused (the review waits); STRICT False
	(a brief, which starts nothing): the first reviewer, with a note."""
	from smk.agents import launch
	from smk.base.flat import submod
	home = _home()
	allowed = reviewers()
	if not allowed:
		raise launch.QuotaRefused("review waits: " + refusal("any other provider", allowed).rsplit("; ", 1)[0])
	quotas, whys = {}, []
	from smk.usage import provider_quota
	for name in allowed:
		provider = home.P.get_provider(name)
		why = usable(name) if usable else None
		why = why or for_master(provider_quota, submod).login_warning(home.STATE, name)
		if not why and not provider.agent_executable(provider.BINS[0]):
			why = "%s not found on PATH" % provider.BINS[0]
		if not why:
			try:
				quotas[name] = launch.check_quota(name)
			except ValueError as ex:
				why = str(ex)
		if why:
			whys.append("%s: %s" % (name, why))
	if quotas:
		return for_master(provider_quota, submod).rank_providers_by_quota(list(quotas), quotas)[0]
	text = "review waits (%s: %s): %s" % (SETTING, ", ".join(allowed), "; ".join(whys))
	if strict:
		raise launch.QuotaRefused(text)
	print("# " + text, file=sys.stderr)
	return allowed[0]


def name_warning(job, kind):
	"""Warn when the name JOB sounds like a review and KIND is none."""
	from smk.base.flat import submod
	from smk.agents import agent_context
	if not for_master(agent_context, submod).is_review(kind) and _LOOKS_LIKE.intersection(re.split("-", job.lower())):
		print("warning: %s looks like a review; use --kind review" % job, file=sys.stderr)
