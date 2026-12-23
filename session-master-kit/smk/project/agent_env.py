"""Which environment variables a started agent, helper CLI, check or test run gets: all but those whose name looks like a secret.

It keeps keys out of the environment and the logs. It is no barrier: a process that may read the user's shell profile still finds them."""
import re

# whole words between underscores, any case; PATH and KEYBOARD are other words
WORDS = frozenset(("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "PASS", "CREDENTIAL", "CREDENTIALS", "PAT",
                   "APIKEY", "ACCESSKEY", "SECRETKEY", "PRIVATEKEY", "APITOKEN", "AUTHTOKEN", "PGPASSWORD",
                   "PASSPHRASE", "SSHPASS", "PW", "KEYS", "TOKENS", "SECRETS", "PASSWORDS"))
KIT_NAMES = ("SESSION_MASTER_FENCE_TOKEN", "SMK_AGENT_RUN_TOKEN")	# the kit's own, which its processes need
_URL_PASSWORD = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@'\"]*:[^/\s@'\"]+@")


def secret(name, value):
	"""True when NAME holds one of WORDS or ends in _PWD, or VALUE holds a URL with user:password@."""
	name = name.upper()
	words = set(name.split("_"))
	if "MAX" in words:
		words.discard("TOKENS")	# MAX_TOKENS is a count, not a token
	return bool(WORDS.intersection(words) or name.endswith("_PWD") or _URL_PASSWORD.search(value))


def clean(env, keep=()):
	"""Return (copy of ENV without secrets, sorted names left out). KEEP (exact names) and KIT_NAMES stay."""
	keep = set(keep).union(KIT_NAMES)
	out = {k: v for k, v in env.items() if k in keep or not secret(k, v)}
	return out, sorted(set(env) - set(out))


def allowed(config, projects=None, key=None):
	"""The names project KEY lists as needed: `agent_env` of projects.KEY, for the home the top level of CONFIG."""
	from smk.project import settings	# only here: tests/kit.py loads this file by its path
	entry = projects.rows[key] if projects and key and key != "home" else config
	return tuple(settings.checked("agent_env", entry.get("agent_env")) or ())


def note(names):
	"""The log line about the NAMES left out; never a value."""
	return "session-master: variables left out because they look like secrets: %s\n" % ", ".join(names)
