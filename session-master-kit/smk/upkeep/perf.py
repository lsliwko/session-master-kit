"""Speed log of the dashboard: what the server needs for the page's requests and what the user of the page waits for.

One line a minute in STATE/perf/YYYY-MM-DD.jsonl, numbers and fixed names only: no texts, paths, project names or addresses.
`Log` collects in memory and writes from its own thread; a line that cannot be written is lost and nothing else happens.
`report` reads the files (master.py perf, the Speed panel). Python standard library only."""
import collections
import contextlib
import datetime
import glob
import json
import os
import sys
import threading
import time

from smk.base import platform_compat as PC

FOLDER = "perf"
KEEP_DAYS = 14
DAY_BYTES = 2 * 1000 * 1000
MINUTE = 60.0
SAMPLES = 400	# values kept of one name in one minute; count and longest stay exact
DEFAULT_LIMIT = 5.0
WARN_AFTER = 600	# seconds a refresh must stay over the limit, and be good again
WARN_EVERY = 6 * 3600
TIMEOUTS_WARN = 3	# time-outs within WARN_AFTER
NOW_SECONDS = 600	# the "now" part of the report
PAGE_VALUES = ("first", "all", "refresh", "age")
PAGE_LIST_MAX = 120	# values of one kind in one bundle
ERROR_NAMES = ("Error", "TypeError", "ReferenceError", "RangeError", "SyntaxError", "other")
ERROR_FILES = ("app.js", "index.html", "other")
ERRORS_MAX = 20
_LOCAL = threading.local()
LOG = None	# the Log of the running server
_VIEW = [None, None]	# (state, minute, limit), data of the Speed panel


def settings(config):
	"""(log on, warning limit in seconds; 0 = no warnings) from the "dashboard" block of the configuration."""
	block = config.get("dashboard") if isinstance(config.get("dashboard"), dict) else {}
	limit = block.get("perf_warn_seconds", DEFAULT_LIMIT)
	if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 0 <= limit < 86400:
		limit = DEFAULT_LIMIT
	return block.get("perf_log") is not False, float(limit)


# ---- marks of the request that the current thread answers ----

def begin():
	"""Start the marks of one request."""
	_LOCAL.marks = {"wait": 0.0, "new": False, "panels": [], "name": None, "size": 0, "status": 0}
	return _LOCAL.marks


def waited(seconds):
	"""The current request waited SECONDS for a lock or another request."""
	marks = getattr(_LOCAL, "marks", None)
	if marks is not None:
		marks["wait"] += seconds


def made_new():
	"""The current request collected data itself instead of taking it from memory."""
	marks = getattr(_LOCAL, "marks", None)
	if marks is not None:
		marks["new"] = True


def note(key, value):
	"""Set the mark KEY of the current request: its "name", the "status" or the "size" of the answer."""
	marks = getattr(_LOCAL, "marks", None)
	if marks is not None:
		marks[key] = value


@contextlib.contextmanager
def locked(lock):
	"""`with lock`, the time until it is free counted as waited."""
	start = time.monotonic()
	with lock:
		waited(time.monotonic() - start)
		yield


@contextlib.contextmanager
def collecting(name):
	"""The block collects data: its time is logged under the fixed NAME."""
	made_new()
	start = time.monotonic()
	try:
		yield
	finally:
		if LOG:
			LOG.add(name, time.monotonic() - start)


def request(marks, seconds):
	"""Log one answered request: the panels it carried, else its route name."""
	if not LOG or not marks["name"]:
		return
	memory, failed = not marks["new"], marks["status"] >= 400
	for name, own, size, broken in marks["panels"] or [(marks["name"], seconds, marks["size"], False)]:
		LOG.add(name, seconds, own, marks["wait"], size, memory, failed or broken)


def panel(name, seconds, size, failed=False):
	"""The current request answered the panel NAME (a fixed id): SECONDS of its own work, SIZE bytes."""
	marks = getattr(_LOCAL, "marks", None)
	if marks is not None:
		marks["panels"].append((name, seconds, size, failed))


def end():
	"""Forget the marks."""
	_LOCAL.marks = None


# ---- collecting ----

def percentile(pairs, share):
	"""The value at SHARE (0..1) of [(value, weight)]: the nearest rank."""
	pairs = sorted(pairs)
	total = sum(w for _, w in pairs)
	seen = 0
	for value, weight in pairs:
		seen += weight
		if seen >= share * total - 1e-9:
			return value
	return pairs[-1][0] if pairs else 0


class _Values:
	"""Count, longest and a bounded sample of one number."""
	__slots__ = ("n", "top", "kept")

	def __init__(self):
		self.n, self.top, self.kept = 0, 0, []

	def add(self, value):
		self.n += 1
		self.top = max(self.top, value)
		if len(self.kept) < SAMPLES:
			self.kept.append(value)
		else:
			self.kept[self.n % SAMPLES] = value

	def row(self):
		"""[count, median, 95th percentile, longest]."""
		pairs = [(v, 1) for v in self.kept]
		return [self.n, round(percentile(pairs, 0.5)), round(percentile(pairs, 0.95)), round(self.top)]


class _Server:
	"""The server numbers of one name in one minute."""

	def __init__(self):
		self.ms, self.own, self.wait = _Values(), _Values(), _Values()
		self.size = self.memory = self.failed = 0

	def row(self):
		"""[n, median, p95, longest, own work p95, longest wait, largest kB, from memory, failed] (times in ms)."""
		return self.ms.row() + [self.own.row()[2], self.wait.row()[3], (self.size + 1023) // 1024, self.memory, self.failed]


class Log:
	"""The collector of one server. STATE: the state folder; POST(text) warns the master; LOOP() -> pid of the task loop."""

	def __init__(self, state, version, on=True, limit=DEFAULT_LIMIT, post=None, loop=None, names=()):
		self.state, self.version, self.on, self.limit = state, version, on, limit
		self.post, self.loop, self.names = post, loop, frozenset(names)
		self._lock = threading.Lock()
		self._flush_lock = threading.Lock()
		self._stop = threading.Event()
		self._thread = None
		self._cpu = {}	# "server" / "loop" -> (pid, CPU seconds) at the last line
		self._at = time.time()
		self._watch = {"over_since": None, "good_since": None, "data_at": 0.0, "timeouts": collections.deque()}
		self._reset()

	def _reset(self):
		self._server, self._page, self._timeouts, self._errors = {}, {}, collections.Counter(), collections.Counter()
		self._timed_out = 0
		self._pages = set()

	def add(self, name, seconds, own=None, wait=0.0, size=0, memory=False, failed=False):
		"""One answer of the server, or one collection of data: NAME is a fixed id."""
		if not self.on:
			return
		with self._lock:
			row = self._server.get(name)
			if row is None:
				row = self._server[name] = _Server()
			row.ms.add(seconds * 1000)
			row.own.add((seconds if own is None else own) * 1000)
			row.wait.add(wait * 1000)
			row.size = max(row.size, size)
			row.memory += bool(memory)
			row.failed += bool(failed)

	def bundle(self, data):
		"""Take the bundle of a page. ValueError when anything in it is not as the page sends it; nothing is taken then."""
		if not isinstance(data, dict) or set(data) - {"page", "timeouts", "timed_out", "errors", *PAGE_VALUES}:
			raise ValueError("unknown field")
		page = data.get("page")
		if not (isinstance(page, str) and len(page) == 8 and set(page) <= set("0123456789abcdef")):
			raise ValueError("page")

		def number(value, top):
			if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= top:
				raise ValueError("number")
			return value

		def whole(value, top):
			if number(value, top) != int(value):
				raise ValueError("whole number")
			return int(value)

		values = {}
		for kind in PAGE_VALUES:
			got = data.get(kind, [])
			if not isinstance(got, list) or len(got) > PAGE_LIST_MAX:
				raise ValueError(kind)
			values[kind] = [number(v, 86400_000) for v in got]
		timeouts = data.get("timeouts", {})
		if not isinstance(timeouts, dict) or not set(timeouts) <= self.names:
			raise ValueError("timeouts")
		timeouts = {k: whole(v, 1000) for k, v in timeouts.items()}
		timed_out = whole(data.get("timed_out", max(timeouts.values(), default=0)), 1000)	# requests; one can name several panels
		errors = data.get("errors", [])
		if not isinstance(errors, list) or len(errors) > ERRORS_MAX:
			raise ValueError("errors")
		found = []
		for row in errors:
			if not (isinstance(row, list) and len(row) == 3 and row[0] in ERROR_NAMES and row[1] in ERROR_FILES):
				raise ValueError("error row")
			found.append((row[0], row[1], whole(row[2], 99999)))
		if not self.on:
			return
		with self._lock:
			if len(self._pages) < 100:
				self._pages.add(page)
			for kind, got in values.items():
				for value in got:
					self._page.setdefault(kind, _Values()).add(value)
			self._timeouts.update(timeouts)
			self._timed_out += timed_out
			for key in found:
				if key in self._errors or len(self._errors) < ERRORS_MAX:
					self._errors[key] += 1

	# ---- once a minute ----

	def _process(self, key, pid):
		"""[CPU seconds since the last line, resident MB] of PID."""
		got = PC.cpu_rss(pid)
		if got is None:
			self._cpu.pop(key, None)
			return [None, None]
		before = self._cpu.get(key)
		self._cpu[key] = pid, got[0]
		used = round(got[0] - before[1], 2) if before and before[0] == pid and got[0] >= before[1] else None
		return [used, round(got[1] / 1048576, 1)]

	def flush(self, now=None):
		"""Write the line of the time since the last one, then judge the warning. Never raises."""
		if not self.on:
			return
		try:
			with self._flush_lock:
				now = time.time() if now is None else now
				loop = self.loop() if self.loop else None
				with self._lock:
					server, page, timeouts, errors, pages = self._server, self._page, self._timeouts, self._errors, len(self._pages)
					timed_out = self._timed_out
					self._reset()
				load = PC.load_average()
				line = {"t": int(now), "v": self.version, "s": {k: server[k].row() for k in sorted(server)},
				        "sys": [*self._process("server", os.getpid()), *self._process("loop", loop), load, pages, round(now - self._at, 1)]}
				self._at = now
				shown = {k: page[k].row() for k in PAGE_VALUES if k in page}
				if timeouts:
					shown["to"] = dict(sorted(timeouts.items()))
				if timed_out:
					shown["tn"] = timed_out
				if errors:
					shown["err"] = [[*key, n] for key, n in sorted(errors.items())]
				if shown:
					line["p"] = shown
				self._write(line, now)
				self._judge(line, now)
		except Exception as ex:	# a fault of the log never reaches the server
			print("dashboard: speed log failed (%s)" % type(ex).__name__, file=sys.stderr)

	def _write(self, line, now):
		"""Append LINE to the file of the day, within the size limit of a day."""
		text = json.dumps(line, separators=(",", ":")) + "\n"
		try:
			folder = os.path.join(self.state, FOLDER)
			os.makedirs(folder, exist_ok=True)
			path = day_path(self.state, now)
			size = os.path.getsize(path) if os.path.exists(path) else 0
			if size + len(text) + 1 > DAY_BYTES:
				return
			with open(path, "ab+") as f:
				if size:
					f.seek(-1, os.SEEK_END)
					if f.read(1) != b"\n":	# a cut line must not swallow this one
						text = "\n" + text
				f.write(text.encode("ascii"))
		except OSError:
			pass

	def _judge(self, line, now):
		"""Post once when a refresh stays slow or time-outs repeat, once when it is good again."""
		if not self.limit or not self.post:
			return
		watch = self._watch
		page = line.get("p") or {}
		times = watch["timeouts"]
		times.extend([now] * min(_requests(page), TIMEOUTS_WARN))
		while times and now - times[0] > WARN_AFTER:
			times.popleft()
		refresh = page.get("refresh")
		if refresh:
			if now - watch["data_at"] > 3 * MINUTE:	# nobody looked in between: start again
				watch["over_since"] = watch["good_since"] = None
			watch["data_at"] = now
			if refresh[2] > self.limit * 1000:
				watch["good_since"] = None
				if watch["over_since"] is None:
					watch["over_since"] = now - MINUTE
			else:
				watch["over_since"] = None
				if watch["good_since"] is None:
					watch["good_since"] = now - MINUTE
		if len(times) >= TIMEOUTS_WARN:
			watch["good_since"] = None
		slow = watch["over_since"] is not None and now - watch["over_since"] >= WARN_AFTER and now - watch["data_at"] <= MINUTE * 1.5
		repeat = len(times) >= TIMEOUTS_WARN
		good = (watch["good_since"] is not None and watch["data_at"] - watch["good_since"] >= WARN_AFTER
		        and now - watch["data_at"] <= MINUTE * 1.5 and not times)	# only refreshes prove that it is good again
		if not (slow or repeat or good):
			return
		path = os.path.join(self.state, FOLDER, "warn.json")
		try:
			with open(path, encoding="utf-8") as f:
				kept = json.load(f)
			at, open_ = float(kept["at"]), bool(kept["open"])
		except (OSError, ValueError, KeyError, TypeError):
			at, open_ = 0.0, False
		if (slow or repeat) and not open_ and now - at >= WARN_EVERY:
			what = ("the 95th percentile of a page refresh has been over %g s for %d minutes" % (self.limit, WARN_AFTER // 60)
			        if slow else "page requests timed out %d or more times within %d minutes" % (TIMEOUTS_WARN, WARN_AFTER // 60))
			text, state = "Dashboard slow: %s; slowest: %s. See master.py perf." % (what, self._slowest(now)), {"at": now, "open": True}
		elif good and open_:
			text, state = "Dashboard speed is good again.", {"at": at, "open": False}
		else:
			return
		try:
			with open(path, "w", encoding="utf-8") as f:
				json.dump(state, f)
		except OSError:
			return	# without the record the post would repeat every minute
		self.post(text)

	def _slowest(self, now):
		"""The name with the longest own time (95th percentile) of the last ten minutes, with that time."""
		worst = ("unknown", 0)
		for row in read(self.state, now - WARN_AFTER, now):
			for name, values in row["s"].items():
				if values[4] > worst[1]:
					worst = name, values[4]
		return "%s (95th percentile %.1f s)" % (worst[0], worst[1] / 1000)

	def start(self):
		"""Write a line every minute from a thread of its own."""
		if not self.on or self._thread:
			return
		self._stop.clear()
		self._at = time.time()
		self._process("server", os.getpid())

		def run():
			while not self._stop.wait(MINUTE):
				self.flush()

		self._thread = threading.Thread(target=run, name="smk-perf", daemon=True)
		self._thread.start()

	def stop(self):
		"""Write what is left and end the thread."""
		self._stop.set()
		self._thread = None
		with self._lock:
			left = self._server or self._page or self._timeouts or self._errors
		if left:
			self.flush()


# ---- reading ----

def day_path(state, now):
	"""The file of the local day of the time NOW."""
	return os.path.join(state, FOLDER, time.strftime("%Y-%m-%d", time.localtime(now)) + ".jsonl")


def _day_files(state):
	"""[(date, path)] of the log files, oldest first."""
	found = []
	for path in glob.glob(os.path.join(glob.escape(os.path.join(state, FOLDER)), "????-??-??.jsonl")):
		try:
			found.append((datetime.date.fromisoformat(os.path.basename(path)[:10]), path))
		except ValueError:
			continue
	return sorted(found)


def prune(state, now=None, dry=False):
	"""Remove the files older than KEEP_DAYS days (today counts) -> the removed paths."""
	first = datetime.date.fromtimestamp(time.time() if now is None else now) - datetime.timedelta(days=KEEP_DAYS - 1)
	gone = []
	for date, path in _day_files(state):
		if date >= first:
			continue
		try:
			if not dry:
				os.remove(path)
			gone.append(path)
		except OSError:
			continue
	return gone


def _number(x, whole=False, low=0):
	"""True for a number as the log writes it: finite, not below LOW, not absurdly large; WHOLE: a count."""
	return isinstance(x, (int, float)) and not isinstance(x, bool) and low <= x <= 1e12 and (not whole or x == int(x))


def _good(row):
	"""True for a line as `Log` writes it."""
	try:
		return (isinstance(row["t"], int) and isinstance(row["v"], str) and len(row["sys"]) == 7
		        and all(x is None or _number(x, low=-1e12) for x in row["sys"])	# a clock set back: seconds below 0
		        and all(len(v) == 9 and all(_number(x) for x in v) and all(_number(v[i], True) for i in (0, 7, 8)) for v in row["s"].values()))
	except (KeyError, TypeError, AttributeError):
		return False


def _page(page):
	"""The page numbers of a line without the damaged ones."""
	def numbers(row, length):
		return isinstance(row, list) and len(row) == length and all(_number(x) for x in row)

	if not isinstance(page, dict):
		return {}
	found = {kind: page[kind] for kind in PAGE_VALUES if numbers(page.get(kind), 4) and _number(page[kind][0], True)}
	to = page.get("to")
	if isinstance(to, dict) and all(_number(x, True) for x in to.values()):
		found["to"] = to
	if _number(page.get("tn"), True):
		found["tn"] = page["tn"]
	errors = page.get("err")
	if isinstance(errors, list):
		found["err"] = [row for row in errors if isinstance(row, list) and len(row) == 4 and row[0] in ERROR_NAMES
		                and row[1] in ERROR_FILES and all(_number(x, True) for x in row[2:])]
	return found


def _requests(page):
	"""The requests of a line that timed out; a line without that number counts the panel named most."""
	return page.get("tn", max((page.get("to") or {}).values(), default=0))


def read(state, since, now=None):
	"""The lines of the time SINCE..NOW; a damaged line is skipped."""
	now = time.time() if now is None else now
	first = datetime.date.fromtimestamp(max(0, since))
	rows = []
	for date, path in _day_files(state):
		if date < first:
			continue
		try:
			with open(path, "rb") as f:
				data = f.read(2 * DAY_BYTES)
		except OSError:
			continue
		for text in data.split(b"\n"):
			try:
				row = json.loads(text)
			except (ValueError, RecursionError):
				continue
			if _good(row) and since <= row["t"] <= now:
				if "p" in row:
					row["p"] = _page(row["p"])
				rows.append(row)
	return rows


def _merged(rows):
	"""{count, median, p95, longest} (ms) of minute rows [n, median, p95, longest]; the percentiles are those of the minute values."""
	rows = [r for r in rows if r and r[0]]
	if not rows:
		return None
	return {"count": sum(r[0] for r in rows), "median": percentile([(r[1], r[0]) for r in rows], 0.5),
	        "p95": percentile([(r[2], r[0]) for r in rows], 0.95), "longest": max(r[3] for r in rows)}


def summary(rows):
	"""The numbers of the lines ROWS."""
	names, timeouts, errors, timed_out = {}, collections.Counter(), collections.Counter(), 0
	for row in rows:
		for name, values in row["s"].items():
			names.setdefault(name, []).append(values)
		page = row.get("p") or {}
		timeouts.update(page.get("to") or {})
		timed_out += _requests(page)
		for kind, file, line, n in page.get("err") or []:
			errors[kind, file, line] += n
	panels = []
	for name in sorted(set(names) | set(timeouts)):
		got = names.get(name, [])
		answer = _merged([v[0:4] for v in got]) or {"count": 0, "median": 0, "p95": 0, "longest": 0}
		panels.append({"name": name, **answer, "own_p95": percentile([(v[4], v[0]) for v in got], 0.95) if got else 0,
		               "wait_longest": max((v[5] for v in got), default=0), "kb": max((v[6] for v in got), default=0),
		               "from_memory": sum(v[7] for v in got), "failed": sum(v[8] for v in got), "timeouts": timeouts[name]})
	panels.sort(key=lambda p: (-p["own_p95"], -p["p95"], p["name"]))

	def largest(values):
		return max((x for x in values if x is not None), default=None)

	def share(cpu_at):
		"""Processor use in percent of one core over the lines that have a number."""
		# the log writes the interval with one decimal: below 0.1 s, also below 0 after a clock step, it says nothing
		got = [(r["sys"][cpu_at], r["sys"][6]) for r in rows
		       if r["sys"][cpu_at] is not None and r["sys"][cpu_at] >= 0 and (r["sys"][6] or 0) >= 0.1]
		return round(100 * sum(c for c, _ in got) / sum(s for _, s in got), 1) if got else None

	return {"minutes": len(rows), "panels": panels,
	        "page": {kind: _merged([(r.get("p") or {}).get(kind) for r in rows]) for kind in PAGE_VALUES},
	        "timeouts": timed_out,
	        "errors": [{"kind": k, "file": f, "line": n, "count": c} for (k, f, n), c in errors.most_common(ERRORS_MAX)],
	        "server": {"cpu_pct": share(0), "rss_mb": largest(r["sys"][1] for r in rows), "loop_cpu_pct": share(2),
	                   "loop_rss_mb": largest(r["sys"][3] for r in rows), "load": largest(r["sys"][4] for r in rows),
	                   "pages": largest(r["sys"][5] for r in rows)}}


def _brief(rows):
	"""One line of a comparison."""
	got = summary(rows)
	slow = next(({"name": p["name"], "own_p95": p["own_p95"]} for p in got["panels"]), None)
	return {"refresh": got["page"]["refresh"], "first": got["page"]["all"], "timeouts": got["timeouts"], "slowest": slow,
	        "cpu_pct": got["server"]["cpu_pct"]}


def report(state, days=1, now=None):
	"""The last ten minutes, the last DAYS * 24 hours, each day and each kit version of the files that are kept."""
	now = time.time() if now is None else now
	kept = read(state, now - KEEP_DAYS * 86400, now)
	period = [r for r in kept if r["t"] >= now - days * 86400]
	by_day, by_version = {}, {}
	for row in kept:
		by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(row["t"])), []).append(row)
		by_version.setdefault(row["v"], []).append(row)
	return {"days": days, "now": summary([r for r in period if r["t"] >= now - NOW_SECONDS]), "period": summary(period),
	        "by_day": [{"day": k, **_brief(v)} for k, v in sorted(by_day.items())],
	        "by_version": [{"version": k, **_brief(v)} for k, v in sorted(by_version.items(), key=lambda kv: kv[1][0]["t"])]}


def _seconds(ms):
	return "-" if ms is None else "%.2f" % (ms / 1000)


def _three(values):
	"""'median / 95th / longest (count)' in seconds."""
	if not values:
		return "no data"
	return "%s / %s / %s s (%d)" % (_seconds(values["median"]), _seconds(values["p95"]), _seconds(values["longest"]), values["count"])


def view(state, on, limit, now=None):
	"""Data of the Speed panel: the refresh now and over 24 hours, the slowest names, time-outs. Read again once a minute."""
	now = time.time() if now is None else now
	key = state, int(now // MINUTE), on, limit
	if _VIEW[0] != key:
		rows = read(state, now - 86400, now) if on else []
		day = summary(rows)
		recent = summary([r for r in rows if r["t"] >= now - NOW_SECONDS])
		slow = sorted(day["panels"], key=lambda p: (-p["p95"], -p["own_p95"], p["name"]))
		_VIEW[:] = key, {"on": on, "limit": limit, "minutes": day["minutes"], "now": recent["page"]["refresh"], "day": day["page"]["refresh"],
		                 "first": day["page"]["all"], "timeouts": day["timeouts"], "timeouts_now": recent["timeouts"],
		                 "rows": [{k: p[k] for k in ("name", "count", "p95", "own_p95", "longest", "timeouts")} for p in slow if p["count"] or p["timeouts"]][:8]}
	return _VIEW[1]


def lines(got):
	"""The report `got` as text."""
	period, page = got["period"], got["period"]["page"]
	if not period["minutes"] and not got["by_day"]:
		return ["No speed data yet: it is written while the dashboard server runs."]
	out = ["Last %d day(s), %d minute(s) with data. Times: median / 95th percentile / longest." % (got["days"], period["minutes"]),
	       "Page first data:  " + _three(page["first"]), "Page all panels:  " + _three(page["all"]),
	       "Page refresh:     " + _three(page["refresh"]), "  last 10 min:    " + _three(got["now"]["page"]["refresh"]),
	       "Age of the data:  " + _three(page["age"]), "Time-outs:        %d" % period["timeouts"]]
	server = period["server"]
	out.append("Server: %s %% of a core, %s MB; task loop: %s %%, %s MB; highest load %s; most open pages %s" % tuple(
		"-" if server[k] is None else server[k] for k in ("cpu_pct", "rss_mb", "loop_cpu_pct", "loop_rss_mb", "load", "pages")))
	out += ["", "%-22s %6s  %-22s %-14s %5s %5s %6s" % ("name", "count", "answer (s)", "own p95 (s)", "wait", "t-o", "failed")]
	for p in period["panels"]:
		out.append("%-22s %6d  %-22s %-14s %5s %5d %6d" % (
			p["name"], p["count"], " / ".join(_seconds(p[k]) for k in ("median", "p95", "longest")),
			_seconds(p["own_p95"]), _seconds(p["wait_longest"]), p["timeouts"], p["failed"]))
	for title, key, rows in (("day", "day", got["by_day"]), ("kit version", "version", got["by_version"])):
		out += ["", "%-12s %-34s %-10s %4s %s" % (title, "refresh", "all panels", "t-o", "slowest (own p95)")]
		for row in rows:
			slow = row["slowest"]
			out.append("%-12s %-34s %-10s %4d %s" % (row[key], _three(row["refresh"]), _seconds(row["first"] and row["first"]["p95"]),
			                                        row["timeouts"], "%s %s s" % (slow["name"], _seconds(slow["own_p95"])) if slow else "-"))
	if period["errors"]:
		out += ["", "Page errors: " + ", ".join("%s %s:%d x%d" % (e["kind"], e["file"], e["line"], e["count"]) for e in period["errors"])]
	return out
