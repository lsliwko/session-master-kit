"""Machine metrics: samples of the sampler become rates, are kept in SQLite (every sample for a short time, averages of 5 minutes for
longer), and are read for findings, a text report, the dashboard curves and a page in the Prometheus text format. Every function takes
the time as an argument or from the samples, so no test has to wait."""
import json
import os
import re
import sqlite3
import time

DEFAULTS = {"enabled": True, "every": 15.0, "raw_days": 2.0, "keep_days": 60.0, "idle_busy": 0.2, "idle_minutes": 5.0,
            "disk_wait": 0.4, "disk_busy": 0.3, "disk_minutes": 5.0, "hang_minutes": 5.0, "hang_cpus": 0.02, "hang_bytes_s": 20000.0,
            "min_mem_gb": 1.0, "max_swap": 0.9, "memory_minutes": 1.0, "max_temp": 85.0, "unreachable_minutes": 2.0, "tell": True,
            "slow_disk_ms": 50.0, "slow_disk_busy": 0.5, "page": False}
BUCKET = 300
GAP = 90.0	# a longer pause between two samples is not counted as time
MEANS = ("busy", "idle", "iowait", "psi_cpu", "psi_io", "psi_mem", "mem_avail_gb", "swap_used_gb", "rx_bps", "tx_bps", "read_bps",
         "write_bps", "riops", "wiops", "load1", "temp")
DISK_MEANS = ("riops", "wiops", "read_bps", "write_bps", "read_ms", "write_ms", "busy")


def limits(raw):
	"""The settings "machine": {"metrics": {...}} over the defaults; a value of another kind is left out."""
	raw = raw if isinstance(raw, dict) else {}
	out = dict(DEFAULTS)
	for key, value in DEFAULTS.items():
		given = raw.get(key)
		if type(value) is bool and type(given) is bool or type(value) is float and type(given) in (int, float) and 0 <= given <= 1e12:
			out[key] = given
	out["every"] = max(out["every"], 1.0)
	return out


def derive(before, now):
	"""The row of the time between the two samples BEFORE and NOW; None when they give none (the first, or a restarted machine)."""
	seconds = now["time"] - before["time"] if before else 0
	if seconds <= 0:
		return None

	def rate(name):
		if name not in now or name not in before or now[name] < before[name]:
			return None
		return (now[name] - before[name]) / seconds

	row = {"ok": 1, "dt": round(min(seconds, GAP), 3), "cpus": now.get("cpus") or 1}
	new, old = now.get("node_cpu_seconds_total"), before.get("node_cpu_seconds_total")
	if new and old:
		delta = {k: new[k] - old.get(k, 0) for k in new}
		total = sum(delta.values())
		if total > 0 and min(delta.values()) >= -1:
			idle, iowait = max(delta.get("idle", 0), 0) / total, max(delta.get("iowait", 0), 0) / total
			row.update(busy=max(0.0, 1 - idle - iowait), idle=idle)
			if "iowait" in new:
				row["iowait"] = iowait
	for key, name in (("psi_cpu", "cpu"), ("psi_io", "io"), ("psi_mem", "memory")):
		value = rate("node_pressure_%s_waiting_seconds_total" % name)
		if value is not None:
			row[key] = min(value, 1.0)
	for key, name in (("rx_bps", "node_network_receive_bytes_total"), ("tx_bps", "node_network_transmit_bytes_total")):
		value = rate(name)
		if value is not None:
			row[key] = value
	disks = {}
	for name, counters in (now.get("disks") or {}).items():
		was = (before.get("disks") or {}).get(name)
		# a disk that is new, or whose counters began again, gives no rate yet
		if was is None or any(type(v) is not str and v < was.get(k, 0) for k, v in counters.items()):
			continue
		delta = {k: v - was[k] for k, v in counters.items() if type(v) is not str and k in was}
		disk = {"kind": counters.get("kind", "disk")}
		for key, total in (("riops", "node_disk_reads_completed_total"), ("wiops", "node_disk_writes_completed_total"),
		                   ("read_bps", "node_disk_read_bytes_total"), ("write_bps", "node_disk_written_bytes_total")):
			if total in delta:
				disk[key] = round(delta[total] / seconds, 2)
		for key, spent, done in (("read_ms", "node_disk_read_time_seconds_total", "node_disk_reads_completed_total"),
		                         ("write_ms", "node_disk_write_time_seconds_total", "node_disk_writes_completed_total")):
			if spent in delta and delta.get(done):
				disk[key] = round(1000 * delta[spent] / delta[done], 3)
		if "node_disk_io_time_seconds_total" in delta:
			disk["busy"] = round(min(delta["node_disk_io_time_seconds_total"] / seconds, 1.0), 4)
		disks[name] = disk
	if disks:
		row["disks"] = disks
		for key in ("riops", "wiops", "read_bps", "write_bps"):
			row[key] = round(sum(d.get(key, 0) for d in disks.values()), 2)
	for key, name in (("mem_avail_gb", "node_memory_MemAvailable_bytes"), ("mem_total_gb", "node_memory_MemTotal_bytes"),
	                  ("swap_total_gb", "node_memory_SwapTotal_bytes")):
		if name in now:
			row[key] = now[name] / 2 ** 30
	if "node_memory_SwapFree_bytes" in now and "swap_total_gb" in row:
		row["swap_used_gb"] = row["swap_total_gb"] - now["node_memory_SwapFree_bytes"] / 2 ** 30
	for key, name in (("load1", "node_load1"), ("temp", "node_hwmon_temp_celsius"), ("speed", "cpu_speed_limit_ratio"),
	                  ("swap_grows", "swap_grows")):
		if name in now:
			row[key] = now[name]
	throttles = rate("node_cpu_core_throttles_total")
	if throttles:
		row["throttled"] = 1
	reader = rate("reader_cpu_seconds_total")
	if reader is not None:
		row["reader"] = reader
	jobs = {}
	for run, use in (now.get("jobs") or {}).items():
		was = (before.get("jobs") or {}).get(run)
		if was:
			part = lambda key: max(0.0, use.get(key, 0) - was.get(key, 0)) / seconds
			job = {"cpus": part("cpu_seconds_total"), "bytes_s": part("io_read_bytes_total") + part("io_write_bytes_total"),
			       "read_bps": part("io_read_bytes_total"), "write_bps": part("io_write_bytes_total")}
			if "io_reads_total" in use:
				job.update(riops=part("io_reads_total"), wiops=part("io_writes_total"))
			jobs[run] = job
	row["jobs"] = jobs
	return {k: round(v, 4) if type(v) is float else v for k, v in row.items()}


class Store:
	"""The samples and findings in one SQLite file, shared by whoever writes and reads."""

	def __init__(self, path):
		os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
		self.path = path
		self.db = sqlite3.connect(path, timeout=10, check_same_thread=False, isolation_level=None)
		for left in range(50, -1, -1):	# the change of the mode does not wait for a lock by itself
			try:
				self.db.execute("PRAGMA journal_mode=WAL")
				break
			except sqlite3.OperationalError:
				if not left:
					raise
				time.sleep(0.1)
		self.db.execute("PRAGMA synchronous=NORMAL")
		for table in ("raw", "five"):
			self.db.execute("CREATE TABLE IF NOT EXISTS %s(machine TEXT, t REAL, data TEXT, PRIMARY KEY(machine, t))" % table)
		self.db.execute("CREATE TABLE IF NOT EXISTS last(machine TEXT PRIMARY KEY, t REAL, data TEXT)")
		self.db.execute("CREATE TABLE IF NOT EXISTS found(machine TEXT, kind TEXT, subject TEXT, since REAL, ended REAL, text TEXT)")
		self.tidied = 0.0

	def close(self):
		self.db.close()

	def add(self, machine, now, row, cfg):
		"""Keep ROW of MACHINE at the time NOW, and renew the average of the 5 minutes it lies in."""
		self.db.execute("INSERT OR REPLACE INTO raw VALUES(?,?,?)", (machine, now, json.dumps(row)))
		start = now - now % BUCKET
		rows = [r for _, r in self.rows(machine, start, start + BUCKET - 1e-3, "raw")]
		self.db.execute("INSERT OR REPLACE INTO five VALUES(?,?,?)", (machine, start, json.dumps(average(rows))))
		if now - self.tidied > 3600:
			self.db.execute("DELETE FROM raw WHERE t < ?", (now - cfg["raw_days"] * 86400,))
			self.db.execute("DELETE FROM five WHERE t < ?", (now - cfg["keep_days"] * 86400,))
			self.db.execute("DELETE FROM found WHERE ended < ?", (now - cfg["keep_days"] * 86400,))
			self.tidied = now

	def keep_last(self, machine, now, sample):
		self.db.execute("INSERT OR REPLACE INTO last VALUES(?,?,?)", (machine, now, json.dumps(sample)))

	def last(self, now, max_age=120):
		"""{machine: its latest sample} of those that are not older than MAX_AGE seconds."""
		found = self.db.execute("SELECT machine, data FROM last WHERE t>=?", (now - max_age,))
		return {machine: json.loads(data) for machine, data in found.fetchall()}

	def rows(self, machine, start, end, table="raw"):
		found = self.db.execute("SELECT t, data FROM %s WHERE machine=? AND t>=? AND t<=? ORDER BY t" % table, (machine, start, end))
		return [(t, json.loads(data)) for t, data in found.fetchall()]

	def machines(self):
		return [r[0] for r in self.db.execute("SELECT DISTINCT machine FROM five ORDER BY machine")]

	def found(self, machine, start):
		rows = self.db.execute("SELECT since, ended, kind, text FROM found WHERE machine=? AND (ended IS NULL OR ended>=?) ORDER BY since",
		                       (machine, start))
		return [{"since": a, "ended": b, "kind": c, "text": d} for a, b, c, d in rows.fetchall()]

	def judge(self, machine, now, cfg):
		"""Compare what holds now with the findings that are open; return the new ones (each is told once, until it ends and returns)."""
		longest = max(cfg[k] for k in ("idle_minutes", "disk_minutes", "hang_minutes", "memory_minutes", "unreachable_minutes"))
		holds = findings(self.rows(machine, now - longest * 60 - GAP, now), now, cfg)
		open_ = {(k, s) for k, s in self.db.execute("SELECT kind, subject FROM found WHERE machine=? AND ended IS NULL", (machine,))}
		for kind, subject in open_ - set(holds):
			self.db.execute("UPDATE found SET ended=? WHERE machine=? AND kind=? AND subject=? AND ended IS NULL", (now, machine, kind, subject))
		new = []
		for key in sorted(set(holds) - open_):
			self.db.execute("INSERT INTO found VALUES(?,?,?,?,NULL,?)", (machine, key[0], key[1], now, holds[key]))
			new.append(holds[key])
		return new


def average(rows):
	"""One row of 5 minutes: the means, the lowest free memory, the seconds covered, what ran and what waited."""
	good = [r for r in rows if r.get("ok")]
	out = {"ok": 1 if good else 0, "seconds": sum(r.get("dt", 0) for r in good), "cpus": max((r.get("cpus", 1) for r in good), default=0)}
	for key in MEANS:
		values = [r[key] for r in good if r.get(key) is not None]
		if values:
			out[key] = round(sum(values) / len(values), 4)
	for key, source, pick in (("mem_low_gb", "mem_avail_gb", min), ("mem_total_gb", "mem_total_gb", max)):
		values = [r[source] for r in good if r.get(source) is not None]
		if values:
			out[key] = pick(values)
	disks = {}
	for r in good:
		for name, disk in (r.get("disks") or {}).items():
			disks.setdefault(name, []).append(disk)
	out["disks"] = {name: dict({"kind": of[-1].get("kind", "disk")}, **{k: round(_mean(of, k), 3) for k in DISK_MEANS if _mean(of, k) is not None})
	                for name, of in disks.items()}
	out["running"] = sorted({tuple(j) for r in good for j in r.get("running") or []})
	out["used_s"] = round(sum(r.get("busy", 0) * r.get("cpus", 1) * r.get("dt", 0) for r in good), 1)
	out["have_s"] = round(sum(r.get("cpus", 1) * r.get("dt", 0) for r in good if "busy" in r), 1)
	out["idle_waiting_s"] = round(sum((1 - r["busy"]) * r.get("cpus", 1) * r.get("dt", 0) for r in good if "busy" in r and r.get("waiting")), 1)
	return out


def _window(rows, now, minutes):
	"""The rows of the last MINUTES when they cover them (a sample may be late by a part of the time), else []."""
	start = now - minutes * 60
	inside = [r for t, r in rows if t > start - 1e-3]
	covered = sum(r.get("dt", 0) for r in inside)
	return inside if inside and covered >= minutes * 60 * 0.9 else []


def _disk_ms(disk):
	"""The time of an operation, reads and writes by their number; 0 when there was none or it is not measured."""
	done = spent = 0.0
	for count, ms in (("riops", "read_ms"), ("wiops", "write_ms")):
		if ms in disk:
			done += disk.get(count, 0)
			spent += disk.get(count, 0) * disk[ms]
	return spent / done if done else 0.0


def _clock(stamp):
	return time.strftime("%H:%M", time.localtime(stamp))


def findings(rows, now, cfg):
	"""{(kind, subject): text} of what holds at NOW. ROWS = [(time, row)] of one machine, oldest first; a row carries "waiting" =
	[[job, title, why]] of the jobs that could run there, and "running" = [[run, title]]."""
	out = {}
	mean = lambda items, key: sum(r[key] for r in items) / len(items)
	down = []
	for t, r in reversed(rows):
		if r.get("ok"):
			break
		down.append((t, r))
	if down and now - down[-1][0] >= cfg["unreachable_minutes"] * 60:
		out[("unreachable", "")] = "%s not reachable since %s: %s" % (_clock(now), _clock(down[-1][0]), down[0][1].get("error") or "no answer")
	if down:
		return out
	window = _window(rows, now, cfg["idle_minutes"])
	if window and all(r.get("ok") and r.get("busy", 1) < cfg["idle_busy"] and r.get("waiting") for r in window):
		waiting = window[-1]["waiting"]
		out[("idle", "")] = "%s idle: %.0f %% busy for %g minutes while %d job(s) wait: %s" % (
			_clock(now), 100 * mean(window, "busy"), cfg["idle_minutes"], len(waiting),
			"; ".join("job %s %s (%s)" % (j[0], j[1], j[2] or "no reason given") for j in waiting[:3]))
	window = _window(rows, now, cfg["disk_minutes"])
	if window and all(r.get("ok") and r.get("psi_io", 0) > cfg["disk_wait"] and r.get("busy", 1) < cfg["disk_busy"] for r in window):
		out[("disk", "")] = "%s disk wait: disk pressure %.0f %% with processors %.0f %% busy for %g minutes; running: %s" % (
			_clock(now), 100 * mean(window, "psi_io"), 100 * mean(window, "busy"), cfg["disk_minutes"],
			", ".join(title for _, title in window[-1].get("running") or []) or "no queue job")
	window = _window(rows, now, cfg["disk_minutes"])
	for name in sorted((window[-1].get("disks") or {}) if window else []):
		seen = [r["disks"][name] for r in window if name in (r.get("disks") or {}) and r.get("ok") and r.get("busy", 1) < cfg["disk_busy"]]
		if len(seen) != len(window) or not all(_disk_ms(d) > cfg["slow_disk_ms"] and d.get("busy", 1) > cfg["slow_disk_busy"] for d in seen):
			continue
		busy = "disk %.0f %% busy" % (100 * mean(seen, "busy")) if "busy" in seen[-1] else "busy time not measured"
		out[("slow_disk", name)] = "%s slow disk %s %s: %.0f ms per operation, %s, processors %.0f %% busy; running: %s" % (
			_clock(now), seen[-1].get("kind", "disk"), name, sum(map(_disk_ms, seen)) / len(seen), busy, 100 * mean(window, "busy"),
			", ".join(title for _, title in window[-1].get("running") or []) or "no queue job")
	window = _window(rows, now, cfg["hang_minutes"])
	for run, title in (window[-1].get("running") or []) if window else []:
		use = [r["jobs"][run] for r in window if run in (r.get("jobs") or {})]
		if len(use) == len(window) and all(u["cpus"] < cfg["hang_cpus"] and u["bytes_s"] < cfg["hang_bytes_s"] for u in use):
			out[("hang", run)] = "%s quiet job: %s used %.3f processors and %.0f bytes/s of disk for %g minutes (hangs or waits)" % (
				_clock(now), title, sum(u["cpus"] for u in use) / len(use), sum(u["bytes_s"] for u in use) / len(use), cfg["hang_minutes"])
	window = _window(rows, now, cfg["memory_minutes"])
	if window and all(r.get("ok") and r.get("mem_avail_gb", 1e9) < cfg["min_mem_gb"] for r in window):
		out[("memory", "")] = "%s memory short: %.1f GB of %.1f GB free" % (_clock(now), window[-1]["mem_avail_gb"], window[-1].get("mem_total_gb", 0))
	if window and all(r.get("ok") and not r.get("swap_grows") and r.get("swap_total_gb", 0) > 0 and r.get("swap_used_gb", 0) > cfg["max_swap"] * r["swap_total_gb"]
	                  for r in window):
		out[("swap", "")] = "%s swap short: %.1f GB of %.1f GB used" % (_clock(now), window[-1]["swap_used_gb"], window[-1]["swap_total_gb"])
	last = rows[-1][1] if rows else {}
	if rows and (last.get("temp", 0) > cfg["max_temp"] or last.get("throttled") or last.get("speed", 1) < 1):
		out[("hot", "")] = "%s hot or slowed down: %s" % (_clock(now), ", ".join(part for part, on in (
			("%.0f °C" % last.get("temp", 0), last.get("temp")), ("processor throttled", last.get("throttled")),
			("speed limited to %.0f %%" % (100 * last.get("speed", 1)), last.get("speed", 1) < 1)) if on))
	return out


def report(store, minutes, now, names=None):
	"""The text of `--report MINUTES`: one block per machine."""
	out = []
	for machine in names or store.machines():
		table = "raw" if minutes <= 2 * 24 * 60 else "five"
		rows = [r for _, r in store.rows(machine, now - minutes * 60, now, table)]
		good = [r for r in rows if r.get("ok")]
		out.append("%s, last %g minutes: %d samples%s" % (machine, minutes, len(rows), ", %d without an answer" % (len(rows) - len(good)) if len(rows) > len(good) else ""))
		if good:
			total = average(good) if table == "raw" else good
			get = (lambda key: total.get(key)) if table == "raw" else (lambda key: _mean(good, key))
			share = lambda key: "n/a" if get(key) is None else "%.0f %%" % (100 * get(key))
			lows = [r.get("mem_low_gb", r.get("mem_avail_gb")) for r in good]
			lows = [v for v in lows if v is not None]
			out.append("  processors %d: busy %s, idle %s, disk wait %s" % (max(r.get("cpus", 0) for r in good), share("busy"), share("idle"), share("iowait")))
			out.append("  pressure: processor %s, disk %s, memory %s" % (share("psi_cpu"), share("psi_io"), share("psi_mem")))
			if lows:
				out.append("  memory low point %.1f GB free of %.1f GB" % (min(lows), max(r.get("mem_total_gb", 0) for r in good)))
			flow = lambda key: (get(key) or 0) / 1024
			out.append("  network in %.0f, out %.0f KB/s" % (flow("rx_bps"), flow("tx_bps")))
			disks = {}
			for r in good:
				for name, disk in (r.get("disks") or {}).items():
					disks.setdefault(name, []).append(disk)
			for name, items in sorted(disks.items()):
				out.append("  %s %s: %s; %s; busy %s" % (items[-1].get("kind", "disk"), name, _side(items, "read", "riops"),
				           _side(items, "write", "wiops"), "not measured" if _mean(items, "busy") is None else "%.0f %%" % (100 * _mean(items, "busy"))))
			if not disks:
				out.append("  disks: not measured")
			costs = [r["reader"] for r in good if "reader" in r]
			if costs:
				out.append("  the reader itself: %.2f %% of one processor" % (100 * sum(costs) / len(costs)))
		found = store.found(machine, now - minutes * 60)
		out += ["  finding%s: %s" % (" (ended %s)" % _clock(f["ended"]) if f["ended"] else "", f["text"]) for f in found] or ["  no findings"]
	return "\n".join(out) if out else "no samples yet"


def _side(items, word, count):
	ops, bytes_s = _mean(items, count), _mean(items, word + "_bps")
	if ops is None:
		return word + " not measured"
	timed = [d for d in items if word + "_ms" in d]
	done = sum(d.get(count, 0) for d in timed)
	ms = sum(d.get(count, 0) * d[word + "_ms"] for d in timed) / done if done else None
	return "%s %.1f op/s, %.0f KB/s, %s" % (word, ops, (bytes_s or 0) / 1024, "no operation timed" if ms is None else "%.1f ms" % ms)


def _mean(rows, key):
	values = [r[key] for r in rows if r.get(key) is not None]
	return sum(values) / len(values) if values else None


RANGES = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}


def curves(store, span, now, day_start, points=120):
	"""The object of GET /api/v2/queue/metrics: per machine at most POINTS steps of busy, disk wait and memory in use (each 0..1, None
	where nothing was measured), the jobs that ran, and the processor hours since DAY_START."""
	seconds = RANGES[span]
	start, step = now - seconds, seconds / points
	out = []
	for machine in store.machines():
		table = "raw" if span == "1h" else "five"
		bins = [[] for _ in range(points)]
		jobs = {}
		for t, r in store.rows(machine, start, now, table):
			index = min(points - 1, int((t - start) / step))
			if r.get("ok"):
				bins[index].append(r)
			for _, title in r.get("running") or []:
				first = jobs.setdefault(title, [index, index])
				first[0], first[1] = min(first[0], index), max(first[1], index)

		def used(items):
			total = _mean(items, "mem_total_gb")
			free = _mean(items, "mem_avail_gb")
			return None if not total or free is None else round(1 - free / total, 3)

		def wait(items):
			value = _mean(items, "psi_io")
			value = _mean(items, "iowait") if value is None else value
			return None if value is None else round(value, 3)

		# averages of 5 minutes are wider apart than the steps of 24 hours at most by a little; a short range keeps its gaps
		today = [r for _, r in store.rows(machine, day_start, now, "five")]
		names = {name: d.get("kind", "disk") for b in bins for r in b for name, d in (r.get("disks") or {}).items()}
		disks = []
		for name, kind in sorted(names.items()):
			of = [[r["disks"][name] for r in b if name in (r.get("disks") or {})] for b in bins]
			line = lambda key, unit=1: [None if _mean(items, key) is None else round(_mean(items, key) / unit, 2) for items in of]
			disks.append({"name": name, "kind": kind, "riops": line("riops"), "wiops": line("wiops"),
			              "read_kbs": line("read_bps", 1024), "write_kbs": line("write_bps", 1024)})
		out.append({"name": machine, "disks": disks, "busy": [None if not b else _round(_mean(b, "busy")) for b in bins],
		            "disk": [None if not b else wait(b) for b in bins], "memory": [None if not b else used(b) for b in bins],
		            "jobs": [{"title": title, "from": a, "to": b} for title, (a, b) in sorted(jobs.items(), key=lambda j: j[1])][-12:],
		            "used_h": round(sum(r.get("used_s", 0) for r in today) / 3600, 1),
		            "have_h": round(sum(r.get("have_s", 0) for r in today) / 3600, 1),
		            "idle_waiting_h": round(sum(r.get("idle_waiting_s", 0) for r in today) / 3600, 1),
		            "findings": [f["text"] for f in store.found(machine, now - 3600) if not f["ended"]]})
	return {"range": span, "points": points, "machines": out}


def _round(value):
	return None if value is None else round(value, 3)


def prometheus(samples):
	"""SAMPLES = {machine: sample} in the Prometheus text format; counters and gauges keep the names of Node Exporter."""
	lines = {}

	def put(name, labels, value):
		lines.setdefault(name, []).append("%s{%s} %s" % (name, ",".join('%s="%s"' % (k, re.sub(r'(["\\\n])', r"\\\1", str(v)))
		                                                  for k, v in labels), repr(float(value))))

	for machine, sample in sorted(samples.items()):
		base = [("machine", machine)]
		for name, value in sample.items():
			if name == "node_cpu_seconds_total":
				for mode, seconds in value.items():
					put(name, base + [("mode", mode)], seconds)
			elif name.startswith("node_"):
				put(name, base, value)
		for device, counters in (sample.get("disks") or {}).items():
			for name, value in counters.items():
				if name.startswith("node_"):
					put(name, base + [("device", device)], value)
		for run, use in (sample.get("jobs") or {}).items():
			for name, value in use.items():
				put("smk_job_" + name, base + [("run", run)], value)
	out = []
	for name, rows in sorted(lines.items()):
		out.append("# TYPE %s %s" % (name, "counter" if name.endswith("_total") else "gauge"))
		out += rows
	return "\n".join(out) + "\n"


class Feed:
	"""The samples of one machine as they arrive: rates, the store, the findings."""

	def __init__(self, store, machine, cfg):
		self.store, self.machine, self.cfg, self.last = store, machine, cfg, None

	def take(self, sample, context=None, now=None):
		"""Keep what SAMPLE adds; CONTEXT = {"waiting": [...], "running": [...]}. Returns the new findings."""
		now = sample["time"] if now is None else now
		row = derive(self.last, dict(sample, time=now))
		self.last = dict(sample, time=now)
		self.store.keep_last(self.machine, now, sample)
		if row is None:
			return []
		row.update(context or {})
		self.store.add(self.machine, now, row, self.cfg)
		return self.store.judge(self.machine, now, self.cfg)

	def lost(self, error, now):
		self.last = None
		self.store.add(self.machine, now, {"ok": 0, "error": str(error)[:200]}, self.cfg)
		return self.store.judge(self.machine, now, self.cfg)
