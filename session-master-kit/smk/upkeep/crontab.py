"""Crontab lines of the recurring tasks: five fields in local time (minute hour day month weekday). Lists, ranges, steps, names of
months and weekdays, 0 and 7 = Sunday, @hourly @daily @weekly @monthly @yearly. Day of month and weekday both given (neither begins
with "*") = either one fits, as cron does. A time which summer time skips runs right after the jump, a doubled time once.
Python standard library only."""
import calendar
import datetime
import re
import time

MAX_LINE = 120
ALIASES = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *"}
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
FIELDS = (("minute", 0, 59, ()), ("hour", 0, 23, ()), ("day of month", 1, 31, ()), ("month", 1, 12, MONTHS), ("weekday", 0, 7, DAYS))
DAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
_ITEM = re.compile(r"(\*|([0-9]{1,2}|[a-z]{3})(?:-([0-9]{1,2}|[a-z]{3}))?)(?:/([0-9]{1,2}))?$")
HORIZON_YEARS = 41	# 29 February on one weekday can be that far away


def _field(text, name, low, high, names):
	out = set()
	for item in text.split(","):
		m = _ITEM.match(item)
		if not m:
			raise ValueError("%s: cannot read %r" % (name, item))

		def value(word, end=False):
			if word.isdigit():
				n = int(word)
			elif word in names:
				n = names.index(word) + (low if names is MONTHS else 0)
				if end and n == 0 and names is DAYS:
					n = 7
			else:
				raise ValueError("%s: unknown value %r" % (name, word))
			if not low <= n <= high:
				raise ValueError("%s: %s is not from %d to %d" % (name, word, low, high))
			return n

		whole, first, last, step = m.groups()
		if whole == "*":
			a, b = low, high
		else:
			a = value(first)
			b = value(last, True) if last else high if step else a
		if b < a:
			raise ValueError("%s: the range %r runs backwards" % (name, item))
		if step is not None and int(step) < 1:
			raise ValueError("%s: the step must be 1 or more" % name)
		out.update(range(a, b + 1, int(step or 1)))
	return out


def parse(line):
	"""Return the parsed form of the crontab LINE; raise ValueError with the reason."""
	if not isinstance(line, str) or not line.strip() or len(line) > MAX_LINE:
		raise ValueError("a cron line is a text of 1 to %d characters" % MAX_LINE)
	text = line.strip().lower()
	if text.startswith("@"):
		if text not in ALIASES:
			raise ValueError("unknown short form %s (known: %s)" % (text, " ".join(ALIASES)))
		text = ALIASES[text]
	parts = text.split()
	if len(parts) != 5:
		raise ValueError("a cron line has five fields (minute hour day month weekday), this one has %d" % len(parts))
	sets = [_field(part, *spec) for part, spec in zip(parts, FIELDS)]
	if 7 in sets[4]:
		sets[4] = (sets[4] - {7}) | {0}
	cron = {"minute": sorted(sets[0]), "hour": sorted(sets[1]), "dom": sets[2], "month": sets[3], "dow": sets[4],
	        "either": not parts[2].startswith("*") and not parts[4].startswith("*"), "parts": parts}
	longest = max(29 if m == 2 else calendar.monthrange(2001, m)[1] for m in cron["month"])
	if not cron["either"] and min(cron["dom"]) > longest:
		raise ValueError("the line never fits: no named month has such a day")
	return cron


def _matches(cron, day):
	if day.month not in cron["month"]:
		return False
	dom, dow = day.day in cron["dom"], day.isoweekday() % 7 in cron["dow"]
	return (dom or dow) if cron["either"] else (dom and dow)


def _epoch(day, hour, minute):
	"""Epoch of a local wall time: the first of a doubled one; a skipped one lands after the jump, later by its length."""
	found = [time.mktime((day.year, day.month, day.day, hour, minute, 0, 0, 0, dst)) for dst in (0, 1)]
	fits = [t for t in found if time.localtime(t)[2:5] == (day.day, hour, minute)]
	return min(fits) if fits else max(found)


def _times(cron, day):
	"""Sorted epochs of the runs of the date DAY."""
	if not _matches(cron, day):
		return []
	start = _epoch(day, 0, 0)
	if _epoch(day + datetime.timedelta(1), 0, 0) - start == 86400:	# no clock change on this day
		return [start + h * 3600 + m * 60 for h in cron["hour"] for m in cron["minute"]]
	return sorted({_epoch(day, h, m) for h in cron["hour"] for m in cron["minute"]})


def next_after(cron, after):
	"""Return the first run later than the epoch AFTER, or None."""
	day = datetime.date(*time.localtime(after)[:3]) - datetime.timedelta(1)
	end = day.year + HORIZON_YEARS
	while day.year < end:
		for t in _times(cron, day):
			if t > after:
				return t
		day += datetime.timedelta(1)
	return None


def upcoming(cron, after, count):
	"""Return up to COUNT runs later than AFTER."""
	out = []
	while len(out) < count:
		after = next_after(cron, after)
		if after is None:
			break
		out.append(after)
	return out


def on_day(cron, now):
	"""Return the runs of the local day of NOW."""
	date = time.localtime(now)[:3]
	today = datetime.date(*date)
	return [t for d in (today - datetime.timedelta(1), today) for t in _times(cron, d) if time.localtime(t)[:3] == date]


def _list(values, name=str):
	"""Words for VALUES in order; three or more in a row become "a to b"."""
	out, i = [], 0
	values = sorted(values)
	while i < len(values):
		j = i
		while j + 1 < len(values) and values[j + 1] == values[j] + 1:
			j += 1
		if j - i >= 2:
			out.append("%s to %s" % (name(values[i]), name(values[j])))
		else:
			out += [name(v) for v in values[i:j + 1]]
		i = j + 1
	return ", ".join(out)


def words(cron):
	"""Return the meaning of a parsed line in words."""
	minutes, hours = cron["minute"], cron["hour"]
	step = re.match(r"\*/(\d+)$", cron["parts"][0])
	if len(hours) == 24 and len(minutes) == 60:
		text = "every minute"
	elif len(hours) == 24 and step and 60 % int(step.group(1)) == 0:
		text = "every %s minutes" % step.group(1)
	elif len(hours) == 24:
		text = "every hour at minute " + _list(minutes)
	elif len(hours) * len(minutes) <= 6:
		text = "at " + ", ".join("%02d:%02d" % (h, m) for h in hours for m in minutes)
	else:
		text = "at minute %s of the hours %s" % (_list(minutes), _list(hours))
	dom = "day %s of the month" % _list(cron["dom"]) if len(cron["dom"]) < 31 else ""
	dow = _list({d or 7 for d in cron["dow"]}, lambda d: DAY_NAMES[d % 7]) if len(cron["dow"]) < 7 else ""
	if dom and dow:
		text += " on %s %s %s" % (dom, "or on" if cron["either"] else "if it is a", dow)
	elif cron["either"] or not (dom or dow):
		text += ", every day"
	else:
		text += " on " + (dom or dow)
	if len(cron["month"]) < 12:
		text += ", in " + _list(cron["month"], lambda m: calendar.month_name[m])
	return text[0].upper() + text[1:]


def preview(line, now=None):
	"""Return {words, next: [3 local time texts]} of LINE; raise ValueError."""
	cron = parse(line)
	now = time.time() if now is None else now
	return {"words": words(cron), "next": [time.strftime("%a %Y-%m-%d %H:%M", time.localtime(t)) for t in upcoming(cron, now, 3)]}
