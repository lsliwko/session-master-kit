#!/usr/bin/env python3
"""Machine metrics: rates from two samples, the findings, the store, the curves, the Prometheus page, the reader on a made-up /proc
and the queue's look at a machine. Made-up samples, a fixed clock, no machines.
Usage: python3 -I tests/default/test-kit-queue-metrics.py [KIT_ROOT]"""
import os
import sys
import time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
import queue_fixture as fx  # noqa: E402
del sys.path[:2]

if os.name == "nt":
	print("SKIP the job queue tests need POSIX")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ok = tkit.ok
Q = fx.load(ROOT)
try:
	from smk.jobqueue import metrics, sampler
	from smk.dashboard import queue_api
except ImportError as ex:
	ok(False, "the kit has the machine metrics (%s)" % ex)
	sys.exit(1)
NOW = 1000000.0 - 1000000.0 % 300 + 20000 * 300
CFG = metrics.limits({})


def check(name, test):
	try:
		ok(test(), name)
	except Exception as ex:
		ok(False, "%s (%s: %s)" % (name, type(ex).__name__, ex))


def row(**more):
	return dict({"ok": 1, "dt": 15.0, "cpus": 8, "busy": 0.5, "psi_io": 0.0, "mem_avail_gb": 8.0, "mem_total_gb": 16.0, "jobs": {},
	             "running": [], "waiting": []}, **more)


def series(minutes, end=NOW, **more):
	return [(end - 15 * i, row(**more)) for i in range(int(minutes * 4) - 1, -1, -1)]


def kinds(rows, now=NOW, cfg=CFG):
	return sorted(k for k, _ in metrics.findings(rows, now, cfg))


# rates
def sample(t, idle, user, **more):
	return dict({"time": t, "cpus": 4, "node_cpu_seconds_total": {"user": user, "idle": idle, "iowait": 0.0}}, **more)


first = sample(NOW, 100, 100, node_pressure_io_waiting_seconds_total=1.0, node_network_receive_bytes_total=1000,
               node_memory_MemAvailable_bytes=2 * 2 ** 30, jobs={"r": {"cpu_seconds_total": 1, "io_read_bytes_total": 0}})
second = sample(NOW + 10, 130, 110, node_pressure_io_waiting_seconds_total=6.0, node_network_receive_bytes_total=21000,
                node_memory_MemAvailable_bytes=2 * 2 ** 30, jobs={"r": {"cpu_seconds_total": 6, "io_read_bytes_total": 500}})
check("busy and idle are shares of the processor time between two samples",
      lambda: (metrics.derive(first, second)["busy"], metrics.derive(first, second)["idle"]) == (0.25, 0.75))
check("pressure, traffic, memory and the use of a job are rates of the same pause", lambda: (
	lambda r: (r["psi_io"], r["rx_bps"], r["mem_avail_gb"], r["jobs"]["r"]) == (0.5, 2000.0, 2.0, {"cpus": 0.5, "bytes_s": 50.0, "read_bps": 50.0, "write_bps": 0.0}))(metrics.derive(first, second)))
check("a restarted machine whose counters went back gives no rate", lambda: "rx_bps" not in metrics.derive(second, dict(first, time=NOW + 20)))
check("a first sample gives no row", lambda: metrics.derive(None, first) is None)

# findings
JOB = [[7, "tests", "needs 8 processors"]]
check("idle for 5 minutes while a job waits", lambda: kinds(series(5, busy=0.1, waiting=JOB)) == ["idle"])
check("its text names the job and why it waits", lambda: "job 7 tests (needs 8 processors)" in metrics.findings(series(5, busy=0.1, waiting=JOB), NOW, CFG)[("idle", "")])
check("idle with nothing waiting is no finding", lambda: kinds(series(5, busy=0.1)) == [])
check("idle for 4 minutes is no finding yet", lambda: kinds(series(4, busy=0.1, waiting=JOB)) == [])
check("one busy sample ends the idle finding", lambda: kinds(series(5, busy=0.1, waiting=JOB)[:-1] + [(NOW, row(busy=0.9, waiting=JOB))]) == [])
check("disk wait: pressure above 40 % with processors under 30 %", lambda: kinds(series(5, psi_io=0.5, busy=0.1)) == ["disk"])
check("disk pressure with busy processors is no finding", lambda: kinds(series(5, psi_io=0.5, busy=0.6)) == [])
QUIET = {"running": [["r", "job 3 build"]], "jobs": {"r": {"cpus": 0.0, "bytes_s": 100.0}}}
check("a running job that uses next to nothing", lambda: kinds(series(5, **QUIET)) == ["hang"]
      and "job 3 build" in list(metrics.findings(series(5, **QUIET), NOW, CFG).values())[0])
check("a job that computes is not quiet", lambda: kinds(series(5, running=[["r", "j"]], jobs={"r": {"cpus": 1.0, "bytes_s": 0.0}})) == [])
check("a job that writes is not quiet", lambda: kinds(series(5, running=[["r", "j"]], jobs={"r": {"cpus": 0.0, "bytes_s": 1e6}})) == [])
check("a job that just started is not quiet", lambda: kinds(series(5)[:-4] + series(1, **QUIET)) == [])
check("memory short", lambda: kinds(series(1, mem_avail_gb=0.5)) == ["memory"])
check("swap short", lambda: kinds(series(1, swap_total_gb=2.0, swap_used_gb=1.9)) == ["swap"])
check("a swap that grows as needed is never short", lambda: kinds(series(1, swap_total_gb=2.0, swap_used_gb=1.9, swap_grows=1)) == [])
check("not reachable for 2 minutes, and nothing else is claimed", lambda: kinds([(t, {"ok": 0, "error": "no route"}) for t, _ in series(3)]) == ["unreachable"])
check("one lost sample is not yet unreachable", lambda: kinds(series(5)[:-1] + [(NOW, {"ok": 0})]) == [])
check("hot", lambda: kinds([(NOW, row(temp=92.0))]) == ["hot"])
check("slowed down", lambda: kinds([(NOW, row(speed=0.7))]) == ["hot"] and kinds([(NOW, row(throttled=1))]) == ["hot"])
check("limits come from the settings", lambda: kinds(series(5, busy=0.4, waiting=JOB), cfg=metrics.limits({"idle_busy": 0.5})) == ["idle"])
check("a setting of another kind is left out", lambda: metrics.limits({"idle_busy": "much", "tell": 3})["idle_busy"] == 0.2 and metrics.limits({"tell": 3})["tell"] is True)

# the store
folder = tkit.temp_dir("metrics-")
store = metrics.Store(os.path.join(folder, "m.sqlite"))


def feed_rows(machine, rows):
	told = []
	for t, r in rows:
		store.add(machine, t, r, CFG)
		told += store.judge(machine, t, CFG)
	return told


idle = lambda end, minutes: series(minutes, end, busy=0.1, waiting=JOB)
check("a finding is told once while it lasts", lambda: len(feed_rows("a", idle(NOW + 600, 10))) == 1)
check("it is told again when it comes back", lambda: len(feed_rows("a", series(1, NOW + 700, busy=0.9) + idle(NOW + 1100, 6))) == 1)
check("the ended one keeps its end", lambda: [bool(f["ended"]) for f in store.found("a", NOW)] == [True, False])


def averages():
	feed_rows("b", series(5, NOW + 285, busy=0.25, running=[["r", "job 1 x"]]))
	rows = store.rows("b", NOW, NOW + 299, "five")
	r = rows[0][1]
	return len(rows) == 1 and (r["busy"], r["seconds"], r["used_s"], r["have_s"], r["mem_low_gb"]) == (0.25, 300.0, 600.0, 2400.0, 8.0)


check("samples become one average per 5 minutes", averages)


def tidy():
	store.tidied = 0
	store.add("b", NOW + 3 * 86400, row(), CFG)
	return not store.rows("b", NOW, NOW + 299) and store.rows("b", NOW, NOW + 299, "five")


check("single samples are kept 2 days, the averages longer", tidy)


def curves():
	feed_rows("c", series(60, NOW, busy=0.25, psi_io=0.1, waiting=JOB, running=[["r", "job 1 x"]]))
	got = metrics.curves(store, "1h", NOW, NOW - 3600)
	c = next(m for m in got["machines"] if m["name"] == "c")
	return (got["points"], len(c["busy"]), c["busy"][-1], c["disk"][-1], c["memory"][-1], c["jobs"][0]["title"]) == (120, 120, 0.25, 0.1, 0.5, "job 1 x") \
		and (c["used_h"], c["have_h"], c["idle_waiting_h"]) == (2.0, 8.0, 6.0)


check("curves of an hour and the processor hours of the day", curves)
check("the report says busy, pressure, memory low point and the findings", lambda: all(
	part in metrics.report(store, 60, NOW, ["c"]) for part in ("busy 25 %", "disk 10 %", "memory low point 8.0 GB", "no findings")))
check("Prometheus text: Node Exporter names with a machine label", lambda: 'node_cpu_seconds_total{machine="m",mode="idle"} 130.0'
      in metrics.prometheus({"m": second}) and "# TYPE node_cpu_seconds_total counter" in metrics.prometheus({"m": second})
      and 'smk_job_cpu_seconds_total{machine="m",run="r"} 6.0' in metrics.prometheus({"m": second}))

# the reader, on a made-up machine
box = tkit.temp_dir("metrics-proc-")


def put(path, text):
	os.makedirs(os.path.dirname(os.path.join(box, path)), exist_ok=True)
	with open(os.path.join(box, path), "w") as f:
		f.write(text)


put("proc/stat", "cpu  100 0 100 700 100 0 0 0\n")
put("proc/meminfo", "MemTotal: 2000 kB\nMemAvailable: 1000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
put("proc/pressure/io", "some avg10=1.00 total=2500000\nfull avg10=0.00 total=1\n")
put("proc/diskstats", " 179 0 mmcblk0 4 0 10 8 2 0 20 900 0 700 0\n 179 1 mmcblk0p1 4 0 10 8 2 0 20 900 0 700 0\n 7 0 loop0 1 0 90 0 1 0 90 0 0 0 0\n")
put("proc/net/dev", "h\nh\n  lo: 9 0 0 0 0 0 0 0 9 0\n eth0: 100 0 0 0 0 0 0 0 200 0\n")
put("sys/block/mmcblk0/device/type", "SD\n")
put("sys/block/loop0/x", "")
ID = "a" * 64
put("sys/fs/cgroup/user.slice/libpod-%s.scope/cpu.stat" % ID, "usage_usec 3000000\n")
put("sys/fs/cgroup/user.slice/libpod-%s.scope/io.stat" % ID, "8:0 rbytes=10 wbytes=30 rios=2 wios=3\n")
put("jobs/smk-q-1/pgid", "55")
put("proc/55/stat", "55 (sh) S 1 55 55 0 -1 0 0 0 0 0 %d %d 0 0 20 0" % (os.sysconf("SC_CLK_TCK"), os.sysconf("SC_CLK_TCK")))
put("proc/55/io", "read_bytes: 5\nwrite_bytes: 7\n")
reader = sampler.Sampler(os.path.join(box, "jobs"), "podman", os.path.join(box, "proc"), os.path.join(box, "sys"))
reader.output = lambda args: "%s smk-q-1-db\n" % ID
taken = {}
check("the reader runs on a made-up /proc", lambda: bool(taken.update(reader.take()) or taken))
check("whole disks only, no loopback", lambda: list(taken["disks"]) == ["mmcblk0"] and taken["node_network_receive_bytes_total"] == 100)
check("operations, bytes and time of a disk, and what kind it is", lambda: taken["disks"]["mmcblk0"] == {
	"kind": "SD card", "node_disk_reads_completed_total": 4, "node_disk_read_bytes_total": 5120, "node_disk_read_time_seconds_total": 0.008,
	"node_disk_writes_completed_total": 2, "node_disk_written_bytes_total": 10240, "node_disk_write_time_seconds_total": 0.9,
	"node_disk_io_time_seconds_total": 0.7})
check("pressure in seconds, memory in bytes", lambda: (taken["node_pressure_io_waiting_seconds_total"], taken["node_memory_MemAvailable_bytes"]) == (2.5, 1024000))
check("a job's use: its process group and the cgroups of its containers", lambda: taken["jobs"] == {"smk-q-1": {
	"cpu_seconds_total": 5.0, "io_read_bytes_total": 15, "io_write_bytes_total": 37, "io_reads_total": 2, "io_writes_total": 3}})

# disks
def disk(reads, writes, read_s=0.0, write_s=0.0, busy_s=None, kind="SSD"):
	out = {"kind": kind, "node_disk_reads_completed_total": reads, "node_disk_writes_completed_total": writes,
	       "node_disk_read_bytes_total": reads * 1024, "node_disk_written_bytes_total": writes * 2048,
	       "node_disk_read_time_seconds_total": read_s, "node_disk_write_time_seconds_total": write_s}
	if busy_s is not None:
		out["node_disk_io_time_seconds_total"] = busy_s
	return out


def two(a, b, seconds=10):
	return metrics.derive({"time": NOW, "disks": a}, {"time": NOW + seconds, "disks": b})


check("operations, KB and ms per operation of each disk, reads and writes apart", lambda: two(
	{"a": disk(0, 0, busy_s=0)}, {"a": disk(100, 50, 0.2, 5.0, 4.0)})["disks"]["a"] == {
	"kind": "SSD", "riops": 10.0, "wiops": 5.0, "read_bps": 10240.0, "write_bps": 10240.0, "read_ms": 2.0, "write_ms": 100.0, "busy": 0.4})
check("a time that is not measured stays absent", lambda: "busy" not in two({"a": disk(0, 0)}, {"a": disk(1, 1)})["disks"]["a"])
check("a disk whose counters began again, or that is gone, gives no rate", lambda: list(two(
	{"a": disk(500, 500), "b": disk(0, 0), "c": disk(0, 0)}, {"a": disk(1, 1), "b": disk(10, 0)})["disks"]) == ["b"])
SLOW = {"a": {"kind": "SD card", "riops": 0.0, "wiops": 4.0, "write_ms": 460.0, "busy": 0.9}}
BUSYJOB = {"running": [["r", "job 9 db"]], "jobs": {"r": {"cpus": 1, "bytes_s": 0}}}
check("a slow disk under an idle processor", lambda: kinds(series(5, busy=0.1, disks=SLOW, **BUSYJOB)) == ["slow_disk"])
check("its text names the disk and the job", lambda: all(p in list(metrics.findings(series(5, busy=0.1, disks=SLOW, **BUSYJOB), NOW, CFG).values())[0]
                                                       for p in ("SD card a", "460 ms", "job 9 db")))
check("a fast disk that is busy is no finding", lambda: kinds(series(5, busy=0.1, disks={"a": dict(SLOW["a"], write_ms=2.0)})) == [])
check("a slow disk under a busy processor is no finding", lambda: kinds(series(5, busy=0.8, disks=SLOW)) == [])
old = metrics.Store(os.path.join(tkit.temp_dir("metrics-old-"), "m.sqlite"))
old.add("o", NOW, {"ok": 1, "dt": 15, "cpus": 4, "busy": 0.5, "disk_bps": 5.0}, CFG)
check("rows without the disk values stay readable", lambda: "disks: not measured" in metrics.report(old, 60, NOW)
      and metrics.curves(old, "1h", NOW, NOW - 3600)["machines"][0]["disks"] == [])
old.add("o", NOW + 15, row(disks=SLOW), CFG)
check("the report and the curves show the disk", lambda: "SD card a: read 0.0 op/s" in metrics.report(old, 60, NOW + 20)
      and "write 4.0 op/s, 0 KB/s, 460.0 ms; busy 90 %" in metrics.report(old, 60, NOW + 20)
      and metrics.curves(old, "1h", NOW + 20, NOW - 3600)["machines"][0]["disks"][0]["wiops"][-1] == 4.0)
old.close()
check("Prometheus names each disk", lambda: 'node_disk_reads_completed_total{machine="m",device="a"} 3.0'
      in metrics.prometheus({"m": {"disks": {"a": disk(3, 0)}}}))
IOREG = """+-o IOBlockStorageDriver  <class IOBlockStorageDriver>
  |   "Statistics" = {"Operations (Write)"=5,"Bytes (Read)"=100,"Total Time (Read)"=2000000000,"Total Time (Write)"=1000000,"Bytes (Write)"=200,"Operations (Read)"=7}
  +-o APPLE SSD X Media  <class IOMedia>
        "BSD Name" = "disk0"
"""
mac = sampler.Sampler()
mac.output = lambda args: IOREG
check("macOS: operations, bytes and time from the disk driver", lambda: mac.darwin_disks() == {"disk0": {
	"kind": "APPLE SSD X", "node_disk_reads_completed_total": 7, "node_disk_read_bytes_total": 100, "node_disk_read_time_seconds_total": 2.0,
	"node_disk_writes_completed_total": 5, "node_disk_written_bytes_total": 200, "node_disk_write_time_seconds_total": 0.001}})


# the queue
def waiting():
	state = {"jobs": [{"id": 1, "state": "done"}, {"id": 2, "state": "waiting", "after": [1], "title": "b", "only": [], "not": ["y"]},
	                  {"id": 3, "state": "waiting", "after": [9], "title": "c", "only": [], "not": []}], "paused": False}
	rows = [{"name": n, "state": s} for n, s in (("x", "online"), ("y", "online"), ("z", "paused"))]
	real = Q.plan.refused
	Q.plan.refused = lambda j, rows: {n: "no" for n in j["not"]}
	try:
		return Q.service.waiting_by_machine(state, rows, {2: "why"}) == {"x": [[2, "b", "why"]], "y": [], "z": []}
	finally:
		Q.plan.refused = real


check("waiting jobs per machine: those that could run there", waiting)


def disk_full():
	state = {"jobs": [{"id": 2, "state": "waiting", "after": [], "title": "b", "only": [], "not": []}], "paused": False}
	rows = [{"name": "x", "state": "over_limit", "_disk": "1 GB disk free, at least 5"}]
	real = Q.plan.refused
	Q.plan.refused = lambda j, rows: {}
	try:
		return Q.service.waiting_by_machine(state, rows, {}) == {"x": []}
	finally:
		Q.plan.refused = real


check("a machine below its free disk limit could run no waiting job: no idle alert", disk_full)

with fx.Env(Q) as env:
	def look():
		runner = {"name": "one", "local": True}
		worker = Q.service.Worker(runner, dict(Q.store.DEFAULTS))
		try:
			worker.round()
			settings = metrics.limits({})
			worker.sample(settings)
			worker.sample(settings)
			made = metrics.Store(Q.store.metrics_path())
			rows = made.rows("one", 0, time.time() + 9)
			latest = made.last(time.time())
			made.close()
			return len(rows) == 1 and rows[0][1]["ok"] == 1 and "node_load1" in latest["one"] and Q.store.metrics_path().startswith(env.place)
		finally:
			worker.link.close()

	check("the queue samples a machine over its own connection", look)
	check("the page is off unless the settings ask for it", lambda: queue_api.page() is None)

	def page():
		real = Q.store.metrics_settings
		Q.store.metrics_settings = lambda: {"page": True}
		try:
			return 'node_load1{machine="one"}' in queue_api.page()
		finally:
			Q.store.metrics_settings = real

	check("the page answers in the Prometheus format", page)
	check("the queue's answer carries the curves", lambda: queue_api.get_queue(None, {})["use"]["machines"][0]["name"] == "one")
	check("the curves of the page come from the same file", lambda: queue_api.get_metrics(None, {"range": ["24h"]})["machines"][0]["name"] == "one")

store.close()
print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
