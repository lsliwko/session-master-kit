"""Mask secrets and personal data in ledger facts and worker diagnostics."""
import math
import re

from smk.project.agent_env import secret_values

_NAMES = r"(?:password|passwd|pwd|passphrase|secret[_-]?key|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret)"
_SECRET_KEY = re.compile(_NAMES + r"$", re.I)
# a value: a quoted text (also with escaped quotes, also not closed) with what clings to it, else the whole word
_VALUE = r"""(?:(?:\\+["'](?:(?!\\+["'])[^\n])*(?:\\+["'])?|"[^"\n]*"?|'[^'\n]*'?)\S*|\S+)"""
_MASKS = tuple((re.compile(pattern, flags), with_) for pattern, flags, with_ in (
	(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S, "***"),
	(r"(://)[^/\s:@'\"]*:[^/\s@'\"]+@", 0, r"\1***@"),
	(r"\b(?:sk-[A-Za-z0-9_-]{16,}|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|"
	 r"AIza[\w-]{30,}|ya29\.[\w-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|xox[abposr]-[\w-]{10,}|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{30,}|"
	 r"eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})", 0, "***"),
	(r"\b(bearer|basic)(\s+)(?=[A-Za-z._~+/=-]*[0-9+/=._~])[A-Za-z0-9._~+/=-]{16,}", re.I, r"\1\2***"),
	(r"(--(?:password|passwd|token|secret|api-key)[ \t]+)(?!-)" + _VALUE, re.I, r"\1***"),
	(r"(" + _NAMES + r"(?:(?:\\*[\"'])?[ \t]*[:=][ \t]*|[ \t]+is[ \t]+))" + _VALUE, re.I, r"\1***"),
	(r"[\w.+%-]+@(?:[\w-]+\.)+[A-Za-z]{2,}", 0, "***"),
))


def mask(value, secrets=None):
	"""VALUE (a JSON value) with keys, tokens, passwords and e-mail addresses in its texts replaced by ***, and made writable:
	no lone surrogate, no infinite number. mask(mask(x)) == mask(x)."""
	if secrets is None:
		secrets = secret_values()
	if isinstance(value, str):
		value = value.encode("utf-8", "replace").decode("utf-8")
		for secret in secrets:
			value = value.replace(secret, "***")
		for pattern, with_ in _MASKS:
			value = pattern.sub(with_, value)
		return value
	if isinstance(value, dict):
		return {mask(k, secrets): "***" if isinstance(v, str) and v and _SECRET_KEY.search(k) else mask(v, secrets)
		        for k, v in value.items()}
	if isinstance(value, list):
		return [mask(v, secrets) for v in value]
	if isinstance(value, float) and not math.isfinite(value):
		return None
	return value
