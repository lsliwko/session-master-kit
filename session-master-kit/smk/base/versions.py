"""Strict JSON and field checks shared by the persisted formats."""
from datetime import date, datetime
from functools import lru_cache
import json
import math
import re

from smk.base.errors import KitError


def _object(items):
	"""Object keys are unique, including in nested records."""
	out = dict(items)
	if len(items) != len(out):
		raise KitError("Duplicate JSON key")
	return out


def _finite(number):
	"""Reject JSON extensions and overflow before a row is used."""
	value = float(number)
	if not math.isfinite(value):
		raise KitError("Nonfinite JSON number")
	return value


def queue_loads(data):
	"""Require unique fields. Legacy jobs alone may contain unbounded minutes."""
	return json.loads(data, object_pairs_hook=_object, parse_float=_finite,
	                  parse_constant=lambda n: math.inf if n == "Infinity" else _finite(n))


def loads(data):
	"""Decode a document without losing duplicate fields or silently accepting infinity."""
	return json.loads(data, object_pairs_hook=_object, parse_float=_finite, parse_constant=_finite)


def check_version(record, key="schema", allowed=(1,)):
	"""A bool is never an integer version."""
	v = record.get(key) if isinstance(record, dict) else None
	if type(v) is not int or v not in allowed:
		raise KitError("Unsupported %s %s (expected %s)" % (key, v if type(v) is int else "or missing version", allowed))


@lru_cache(maxsize=256)
def _fields(spec):
	"""Compile a field list once per record kind."""
	fields = dict(word.split(":") for word in spec.split())
	return {k.rstrip("?"): v for k, v in fields.items()}, {k for k in fields if not k.endswith("?")}


def _valid(value, kind):
	"""Exact wire types, including the timezone on an instant."""
	if kind.endswith("~"):
		return value is None or _valid(value, kind[:-1])
	if kind in ("s", "i", "o", "b", "a"):
		return type(value) is {"s": str, "i": int, "o": dict, "b": bool, "a": list}[kind]
	if kind in ("1", "3"):
		return type(value) is int and value == int(kind)
	if kind in ("e", "f"):
		return type(value) is int or type(value) is float and math.isfinite(value)
	if kind.startswith("["):
		return type(value) is list and all(_valid(v, kind[1:-1]) for v in value)
	if kind == "pair":
		return _valid(value, "[i]") and len(value) == 2 and value[0] > 0 and value[1] >= 0
	if isinstance(value, str):
		try:
			if kind == "d":
				return date.fromisoformat(value).isoformat() == value
			if kind == "t":
				return datetime.fromisoformat(value).tzinfo is not None
		except ValueError:
			return False
	return False


def check(row, spec):
	"""Report only field names, never the private contents."""
	fields, required = _fields(spec)
	if not isinstance(row, dict):
		raise KitError("Expected a JSON object")
	missing = required - row.keys()
	if missing:
		raise KitError("Missing " + ", ".join(sorted(missing)))
	for name, value in row.items():
		if name not in fields or not _valid(value, fields[name]):
			label = name if isinstance(name, str) and re.fullmatch("[a-zA-Z0-9_]{1,40}", name) else "(unknown)"
			raise KitError("Unexpected field or invalid type for " + label)
