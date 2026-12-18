"""Timestamps in local state, UTC session statistics and offset-aware ledger events."""
import time


def _parse(value, utc, fmt):
	"""Read ISO dates and times or an exact record format. An explicit offset takes precedence."""
	from datetime import datetime, timezone
	if not isinstance(value, str) or not value:
		return None
	try:
		if fmt:
			dt = datetime.strptime(value, fmt)
		else:
			text = value.strip()
			if text.endswith(("Z", "z")):
				text = text[:-1] + "+00:00"
			try:
				dt = datetime.fromisoformat(text)
			except ValueError:
				# Earlier records can carry a note after the last time field.
				if text[10:12] == " (" or text[19:21] == " (":
					dt = datetime.fromisoformat(text.split(" (", 1)[0])
				elif text[16:17] == " ":
					dt = datetime.fromisoformat(text[:16])
				else:
					raise
		if utc and dt.tzinfo is None:
			dt = dt.replace(tzinfo=timezone.utc)
		return dt.timestamp()
	except (ValueError, OSError, OverflowError):
		return None


def parse_local(value, fmt=None):
	"""Epoch seconds or None. Interpret timestamps without an offset in local time."""
	return _parse(value, False, fmt)


def parse_utc(value, fmt=None):
	"""Epoch seconds or None. Interpret timestamps without an offset as UTC."""
	return _parse(value, True, fmt)


def format_local(ts=None, fmt="%Y-%m-%d %H:%M:%S", *, offset=False):
	"""Format local time, optionally as a ledger timestamp with its UTC offset."""
	if offset:
		from datetime import datetime
		return datetime.fromtimestamp(time.time() if ts is None else ts).astimezone().isoformat(timespec="seconds")
	return time.strftime(fmt, time.localtime(ts))


def format_utc(ts=None, fmt="%Y-%m-%dT%H:%M:%SZ"):
	"""Format a UTC timestamp, using the current time when omitted."""
	return time.strftime(fmt, time.gmtime(ts))


def ago(t):
	"""Age of a timestamp as `N min` or `N h`."""
	m = int((time.time() - t) / 60)
	return f"{m} min" if m < 120 else f"{m // 60} h"
