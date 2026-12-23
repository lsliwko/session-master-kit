"""Prompt cache lifetime of the master and of the sub-agents, per provider: the value the host settings hold, the choice, what the
transcripts show was used, and the recommended one. Only apply() and `context-tune --apply-host` write it, both on the user's order.

Recommendation: from the ledger rows with `cache_pauses` = [pauses of 5 to 60 minutes, context tokens a pause left to re-use, tokens of
it written again]. With P the re-usable tokens and W the other cache writes, the writes cost (W + P) x the 5-minute price with a
5-minute lifetime, and W x the 1-hour price + P x the cache-read price with 1 hour. For a session that ran with 5 minutes only, the
tokens it did write again replace P in the first sum and the rest of P is read. Longer and shorter pauses cost the same with both.
"""
import os

from smk.base import platform_compat as PC
from smk.usage import session_roles

ROLES = ("master", "agent")
CHOICES = ("5m", "1h")
PAUSE_AFTER, PAUSE_UP_TO = 300, 3600	# seconds: a pause longer than the short and not longer than the long lifetime


def pause(gap, previous, context, written):
	"""Return (re-usable tokens, tokens written again) of a request GAP seconds after one with PREVIOUS context tokens, or None when
	GAP is no pause the lifetime matters for. CONTEXT and WRITTEN: the request's context and cache write tokens."""
	if gap is None or not PAUSE_AFTER < gap <= PAUSE_UP_TO or not previous:
		return None
	return min(previous, context), max(written - max(context - previous, 0), 0)


def measure(rows, index, model_rates, extra_1h, minimum=1, cutoff=None, row_end=None):
	"""Return {provider: {role: entry}} of the ledger ROWS that wrote to the cache and ended after CUTOFF.

	An entry: sessions, written_5m and written_1h (tokens by the lifetime really used), measured (sessions with recorded pauses),
	pauses, reused (tokens), usd_5m and usd_1h (the writes of the measured sessions with either lifetime) and `recommended`, "5m",
	"1h" or None with fewer than MINIMUM measured sessions that have a price.
	"""
	out = {}
	for r in rows:
		role = session_roles.session_role(r, index) if isinstance(r, dict) else ""
		if role not in ROLES:
			continue
		written, long = r.get("cache_creation") or 0, r.get("cache_creation_1h") or 0
		if not written or (cutoff is not None and (row_end(r) is None or row_end(r) < cutoff)):
			continue
		e = out.setdefault(r.get("provider") or "claude", {}).setdefault(role, dict.fromkeys(
			("sessions", "written_5m", "written_1h", "measured", "pauses", "reused", "usd_5m", "usd_1h"), 0))
		e["sessions"] += 1
		e["written_5m"] += written - long
		e["written_1h"] += long
		rates, found = model_rates(str(r.get("model") or "")), r.get("cache_pauses")
		if not rates or not found:
			continue
		count, reused, again = found
		other = written - again
		e["measured"] += 1
		e["pauses"] += count
		e["reused"] += reused
		back = reused if long else again	# a session that ran with 5 minutes shows what was written again; the rest of P was read
		e["usd_5m"] += ((other + back) * rates[2] + (reused - back) * rates[1]) / 1e6
		e["usd_1h"] += (other * (rates[2] + extra_1h(str(r.get("model") or ""))) + reused * rates[1]) / 1e6
	for roles in out.values():
		for e in roles.values():
			e["recommended"] = ("1h" if e["usd_1h"] < e["usd_5m"] else "5m") if e["measured"] >= max(minimum, 1) else None
			e["usd_5m"], e["usd_1h"] = round(e["usd_5m"], 4), round(e["usd_1h"], 4)
	return out


def settings_path(project, config, provider, compact_config):
	"""Return the host settings file of PROVIDER (a Provider) that holds its cache lifetime keys."""
	named = compact_config((config or {}).get("main_context"))["claude_settings"] if provider.NAME == "claude" else None
	return os.path.join(project, named or provider.COMPACT_SETTINGS_FILE)


def chosen(P, state, config, provider, role):
	"""Return the lifetime to write for ROLE of the provider id PROVIDER: the dashboard's choice, else the config file's key, else None."""
	rule = (P.saved_settings(state, config).get("provider_rules") or {}).get(provider)
	value = rule.get(role + "_cache_ttl") if isinstance(rule, dict) else None
	if value:
		return value
	key = P.get_provider(provider).CACHE_TTL_KEYS.get(role)
	return (config or {}).get(key) if role == "agent" and key else None


def write_host(P, state, config, project, provider, compact_config, path=None, dry_run=False, roles=ROLES):
	"""Write the chosen lifetimes of the provider id PROVIDER into its settings file PATH; return [(key, old, new)] of the changes.

	A role without a choice keeps its key. Raises ValueError for a value that is no lifetime (nothing is written then)."""
	prov = P.get_provider(provider)
	wanted = {role: chosen(P, state, config, provider, role) for role in prov.CACHE_TTL_KEYS if role in roles}
	for role, value in wanted.items():
		if value is not None and value not in CHOICES:
			raise ValueError("%s must be one of %s, not %r" % (prov.CACHE_TTL_KEYS[role], ", ".join(CHOICES), value))
	path = path or settings_path(project, config, prov, compact_config)
	changes = []
	for role, value in wanted.items():
		if value is not None:
			key = prov.CACHE_TTL_KEYS[role]
			changes += [(key, old, new) for _, old, new in prov.apply_setting(path, key, value, P.write_atomic, dry_run=dry_run)]
	return changes


def check(P, config, project, provider, choices, compact_config):
	"""Raise ValueError unless every value of CHOICES = {role: "5m" | "1h" | None} can be set for the provider id PROVIDER and, with
	CHOICES, its settings file can be read and, where the choices change it, written (OSError else). Nothing is written."""
	prov = P.get_provider(provider)
	for role, value in choices.items():
		if role not in ROLES or prov is None or role not in prov.CACHE_TTL_KEYS:
			raise ValueError("%s has no cache lifetime setting for the %s" % (provider, role))
		if value is not None and value not in CHOICES:
			raise ValueError("the cache lifetime must be one of %s" % ", ".join(CHOICES))
	if choices:
		path = settings_path(project, config, prov, compact_config)
		for role, value in choices.items():
			key = prov.CACHE_TTL_KEYS[role]
			if value is None and role == "agent":	# no choice: the config file's value is written then (chosen)
				value = (config or {}).get(key)
			try:
				changes = prov.apply_setting(path, key, value, None, dry_run=True)
			except ValueError as ex:
				raise ValueError("the settings file %s cannot be used (%s); nothing saved" % (path, ex))
			if value is not None and changes and prov.read_only(path):
				raise OSError("%s is read-only; not written" % path)


def apply(P, state, config, project, provider, choices, compact_config):
	"""Save the CHOICES = {role: "5m" | "1h" | None (no choice)} of PROVIDER and write them into its settings file; return the changes."""
	check(P, config, project, provider, choices, compact_config)

	def change(doc):
		"""Set the lifetime keys of the provider's rule in the saved settings DOC."""
		if not isinstance(doc.get("provider_rules"), dict):	# the first saved rule replaces the configured ones: start from those
			doc["provider_rules"] = dict(P.saved_settings(state, config).get("provider_rules") or {})
		rules = doc["provider_rules"]
		rule = rules[provider] = dict(rules[provider]) if isinstance(rules.get(provider), dict) else {}
		for role, value in choices.items():
			if value is None:
				rule.pop(role + "_cache_ttl", None)
			else:
				rule[role + "_cache_ttl"] = value
		return doc

	os.makedirs(state, exist_ok=True)
	PC.state_files().update_json(os.path.join(state, "general-settings.json"), change, indent=2)
	return write_host(P, state, config, project, provider, compact_config, roles=choices)


def view(P, state, config, project, provider, role, doc, compact_config):
	"""Return the cache lifetime of ROLE of the provider id PROVIDER for the CLI and the dashboard.

	{"offered" (the kit can set it), "in_use" (the value in the settings file, None = the host's default), "chosen", "recommended",
	"reason", "note" (how to set it, or why not)}; DOC is the tuning document."""
	prov = P.get_provider(provider)
	offered = role in prov.CACHE_TTL_KEYS
	e = (((doc or {}).get("cache") or {}).get(provider) or {}).get(role)
	out = {"offered": offered, "in_use": None, "chosen": None, "recommended": prov.CACHE_TTL_RECOMMENDED, "reason": "", "note": prov.CACHE_TTL_NOTE}
	if offered:
		out["in_use"] = prov.held_setting(settings_path(project, config, prov, compact_config), prov.CACHE_TTL_KEYS[role])
		out["chosen"] = chosen(P, state, config, provider, role)
		out["recommended"] = e["recommended"] if e else None
	if e:
		out["reason"] = "used: %s tokens written for 5 minutes, %s for 1 hour" % (format(e["written_5m"], ","), format(e["written_1h"], ","))
		if e["measured"]:
			out["reason"] += "; %d pause(s) of 5 to 60 minutes, %s tokens to re-use: cache writes of %d session(s) cost $%.2f with 5m, $%.2f with 1h" % (
				e["pauses"], format(e["reused"], ","), e["measured"], e["usd_5m"], e["usd_1h"])
		else:
			out["reason"] += "; no session with recorded pauses and a price yet"
	elif offered:
		out["reason"] = "no session with cache writes recorded"
	return out
