"""The limits of the values a user sets. Dashboard, command line and configuration take the same check from here."""
from smk.base.errors import KitError

TITLE_MAX = 200	# task title, characters
TEXT_MAX = 4000	# task and question text
QUESTION_TITLE_MAX = 120
REMINDER_MAX = 3500	# one task loop reminder
REMINDER_ROWS_MAX = 200	# task loop reminders in one list
SECONDS_MAX = 2 ** 53 - 1	# longest interval: whole seconds the browser can hold exactly
ESTIMATE_MAX = 365 * 86400
PERCENT_MIN, PERCENT_MAX = 0, 100
# What the page puts on its number fields: the server is the one place for them.
VALUE_LIMITS = {
	"threshold": {"min": PERCENT_MIN, "max": PERCENT_MAX, "step": 0.1},
	"low_below": {"min": PERCENT_MIN, "max": PERCENT_MAX, "step": "any"},
	"remaining": {"min": PERCENT_MIN, "max": PERCENT_MAX, "step": "any"},
	"question_title": {"maxlength": QUESTION_TITLE_MAX},
}


def check_length(what, value, limit, saved=""):
	"""Raise ValueError when VALUE is longer than LIMIT characters; an already SAVED longer text may stay as long as it is."""
	allowed = max(limit, len(saved or ""))
	if len(value) > allowed:
		raise ValueError("The %s must be at most %d characters (it has %d)" % (what, allowed, len(value)))


def whole_seconds(value, low=1):
	"""Return True when VALUE is a whole number of seconds from LOW to SECONDS_MAX."""
	return type(value) is int and low <= value <= SECONDS_MAX


def estimate(parse, raw):
	"""Return PARSE(RAW) as an estimate in seconds: more than 0 and at most ESTIMATE_MAX, else ValueError."""
	try:
		seconds = parse(raw)
	except OverflowError:
		seconds = ESTIMATE_MAX + 1
	if seconds is not None and not 0 < seconds <= ESTIMATE_MAX:
		raise ValueError("The estimate must be a duration such as 30m, 1h30m or 2d, more than 0 and at most 365 days (got %s)" % str(raw)[:40])
	return seconds


def check_estimate(plugin, raw):
	"""Raise KitError for an estimate RAW that the progress PLUGIN reads as outside the limits."""
	parse = getattr(plugin, "parse_duration", None) if raw else None
	if parse:
		try:
			estimate(parse, raw)
		except ValueError as ex:
			raise KitError(str(ex)) from ex
