"""Reads the counters of the machine it runs on, with names and units as in Node Exporter. The queue sends this source to a machine
before agent.py, so it uses the standard library only and imports nothing of the kit. Linux reads /proc and /sys; macOS asks the Mach
kernel for the processor times and runs vm_stat, sysctl, netstat and ioreg."""
import os
import re
import subprocess
import sys
import time


class Sampler:
	"""`take()` returns one sample: counters since the start of the machine, gauges of now, and the use of the queue's running jobs."""

	def __init__(self, jobs=None, containers=None, proc="/proc", sys_root="/sys"):
		self.jobs, self.containers, self.proc, self.sys = jobs, containers, proc, sys_root
		self.names = {}	# container id -> name

	def read(self, *parts):
		try:
			with open(os.path.join(*parts), errors="replace") as f:
				return f.read()
		except OSError:
			return ""

	def output(self, args):
		try:
			return subprocess.run(args, capture_output=True, text=True, timeout=20, errors="replace").stdout
		except (OSError, subprocess.SubprocessError):
			return ""

	def take(self):
		row = {"time": time.time(), "cpus": os.cpu_count() or 1}
		try:
			row["node_load1"] = os.getloadavg()[0]
		except (OSError, AttributeError):
			pass
		if os.path.exists(os.path.join(self.proc, "stat")):
			self.linux(row)
		elif sys.platform == "darwin":
			self.darwin(row)
		row["jobs"] = self.job_use()
		used = os.times()
		row["reader_cpu_seconds_total"] = used.user + used.system + used.children_user + used.children_system
		return row

	def linux(self, row):
		tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
		for line in self.read(self.proc, "stat").splitlines():
			words = line.split()
			if words and words[0] == "cpu":
				names = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
				row["node_cpu_seconds_total"] = {n: int(v) / tick for n, v in zip(names, words[1:])}
		memory = {}
		for line in self.read(self.proc, "meminfo").splitlines():
			words = line.split()
			if len(words) > 1:
				memory[words[0].rstrip(":")] = int(words[1]) * 1024
		for name in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
			if name in memory:
				row["node_memory_%s_bytes" % name] = memory[name]
		for name in ("cpu", "io", "memory"):
			found = re.search(r"^some .*total=(\d+)", self.read(self.proc, "pressure", name), re.M)
			if found:
				row["node_pressure_%s_waiting_seconds_total" % name] = int(found.group(1)) / 1e6
		row["disks"] = self.linux_disks()
		received = sent = 0
		for line in self.read(self.proc, "net", "dev").splitlines()[2:]:
			name, _, rest = line.partition(":")
			words = rest.split()
			if len(words) > 8 and not name.strip().startswith(("lo", "veth", "docker", "br-", "podman", "virbr")):
				received += int(words[0])
				sent += int(words[8])
		row.update(node_network_receive_bytes_total=received, node_network_transmit_bytes_total=sent)
		temps = []
		base = os.path.join(self.sys, "class", "thermal")
		for name in self.listdir(base):
			value = self.read(base, name, "temp").strip()
			if name.startswith("thermal_zone") and value.isdigit():
				temps.append(int(value) / 1000)
		base = os.path.join(self.sys, "class", "hwmon")
		for name in self.listdir(base):
			if self.read(base, name, "name").strip() in ("k10temp", "coretemp", "cpu_thermal", "zenpower"):
				value = self.read(base, name, "temp1_input").strip()
				if value.isdigit():
					temps.append(int(value) / 1000)
		if temps:
			row["node_hwmon_temp_celsius"] = max(temps)
		base = os.path.join(self.sys, "devices", "system", "cpu")
		counts = [self.read(base, n, "thermal_throttle", "core_throttle_count").strip() for n in self.listdir(base) if re.fullmatch(r"cpu\d+", n)]
		if any(c.isdigit() for c in counts):
			row["node_cpu_core_throttles_total"] = sum(int(c) for c in counts if c.isdigit())

	def linux_disks(self):
		"""{device: counters} of the whole disks: a partition or a mapped device counts the same operations again."""
		names = {d for d in self.listdir(os.path.join(self.sys, "block")) if not d.startswith(("loop", "ram", "zram", "dm-", "md", "sr"))}
		found = {}
		for line in self.read(self.proc, "diskstats").splitlines():
			words = line.split()
			if len(words) > 12 and words[2] in names:
				v = [int(w) for w in words[3:13]]
				found[words[2]] = {"kind": self.disk_kind(words[2]), "node_disk_reads_completed_total": v[0], "node_disk_read_bytes_total": v[2] * 512,
				                   "node_disk_read_time_seconds_total": v[3] / 1000, "node_disk_writes_completed_total": v[4],
				                   "node_disk_written_bytes_total": v[6] * 512, "node_disk_write_time_seconds_total": v[7] / 1000,
				                   "node_disk_io_time_seconds_total": v[9] / 1000}
		return found

	def disk_kind(self, name):
		base = os.path.join(self.sys, "block", name)
		if name.startswith("mmcblk"):
			return "SD card" if self.read(base, "device", "type").strip() == "SD" else "eMMC"
		if name.startswith("nvme"):
			return "SSD"
		return "hard disk" if self.read(base, "queue", "rotational").strip() == "1" else "disk"

	def darwin_disks(self):
		"""The statistics of the disk drivers: operations, bytes and time, reads and writes apart. The busy time is not among them."""
		found = {}
		text = self.output(["/usr/sbin/ioreg", "-r", "-c", "IOBlockStorageDriver", "-l", "-d", "2", "-w", "0"])
		keys = (("Operations (Read)", "node_disk_reads_completed_total", 1), ("Bytes (Read)", "node_disk_read_bytes_total", 1),
		        ("Total Time (Read)", "node_disk_read_time_seconds_total", 1e-9), ("Operations (Write)", "node_disk_writes_completed_total", 1),
		        ("Bytes (Write)", "node_disk_written_bytes_total", 1), ("Total Time (Write)", "node_disk_write_time_seconds_total", 1e-9))
		for part in re.split(r"^\+-o ", text, flags=re.M):
			numbers = dict(re.findall(r'"([A-Za-z ]+\((?:Read|Write)\))"=(\d+)', part))
			name = re.search(r'"BSD Name" = "(\w+)"', part)
			media = re.search(r"-o (.+?) Media  <class IOMedia", part)
			if name and all(k in numbers for k, _, _ in keys):
				found[name.group(1)] = dict({"kind": media.group(1) if media else "disk"}, **{n: int(numbers[k]) * f for k, n, f in keys})
		return found

	def listdir(self, path):
		try:
			return os.listdir(path)
		except OSError:
			return []

	def darwin(self, row):
		try:
			import ctypes
			libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
			ticks, count = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
			libc.mach_host_self.restype = ctypes.c_uint
			libc.host_statistics.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
			if not hasattr(self, "host"):
				self.host = libc.mach_host_self()
			if libc.host_statistics(self.host, 3, ticks, ctypes.byref(count)) == 0:	# HOST_CPU_LOAD_INFO, 100 ticks a second
				row["node_cpu_seconds_total"] = {n: ticks[i] / 100 for i, n in enumerate(("user", "system", "idle", "nice"))}
		except (OSError, ImportError, AttributeError):
			pass
		row["swap_grows"] = 1	# macOS adds swap files as needed: a nearly full swap is not a shortage
		text = self.output(["/usr/bin/vm_stat"]).splitlines()
		found = self.output(["/usr/sbin/sysctl", "-n", "hw.memsize", "vm.swapusage"]).splitlines()
		try:
			page = int(text[0].split("page size of")[1].split()[0])
			pages = sum(int(line.split(":")[1].strip(" .")) for line in text[1:]
			            if line.split(":")[0] in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"))
			row.update(node_memory_MemTotal_bytes=int(found[0]), node_memory_MemAvailable_bytes=pages * page)
			swap = dict(re.findall(r"(total|free) = ([\d.]+)M", found[1]))
			row.update(node_memory_SwapTotal_bytes=int(float(swap["total"]) * 2 ** 20), node_memory_SwapFree_bytes=int(float(swap["free"]) * 2 ** 20))
		except (ValueError, IndexError, KeyError):
			pass
		received, sent, seen = 0, 0, set()
		for line in self.output(["/usr/sbin/netstat", "-ibn"]).splitlines()[1:]:
			words = line.split()
			if len(words) >= 10 and words[0].startswith("en") and words[0] not in seen and words[2].startswith("<Link"):
				seen.add(words[0])
				received += int(words[-5])
				sent += int(words[-2])
		row.update(node_network_receive_bytes_total=received, node_network_transmit_bytes_total=sent)
		row["disks"] = self.darwin_disks()
		found = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", self.output(["/usr/bin/pmset", "-g", "therm"]))
		if found:
			row["cpu_speed_limit_ratio"] = int(found.group(1)) / 100

	# ---- the queue's running jobs ----

	def job_use(self):
		"""{run: {"cpu_seconds_total", "io_bytes_total"}} of the runs without a result: the processes of the run's group, and the cgroups
		of the containers that carry its name."""
		if not self.jobs or not os.path.exists(os.path.join(self.proc, "stat")):
			return {}
		groups, found = {}, {}
		for run in self.listdir(self.jobs):
			folder = os.path.join(self.jobs, run)
			if os.path.exists(os.path.join(folder, "exit.json")):
				continue
			group = self.read(folder, "pgid").strip()
			if group.isdigit():
				groups[int(group)] = run
				found[run] = {"cpu_seconds_total": 0.0, "io_read_bytes_total": 0, "io_write_bytes_total": 0}
		if not found:
			return {}
		tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
		for pid in self.listdir(self.proc):
			if not pid.isdigit():
				continue
			words = self.read(self.proc, pid, "stat").rpartition(")")[2].split()	# state ppid pgrp ... utime(11) stime cutime cstime
			run = groups.get(int(words[2])) if len(words) > 14 else None
			if run:
				found[run]["cpu_seconds_total"] += sum(int(v) for v in words[11:15]) / tick
				for line in self.read(self.proc, pid, "io").splitlines():
					if line.startswith(("read_bytes:", "write_bytes:")):
						found[run]["io_%s_bytes_total" % line.split("_")[0]] += int(line.split()[1])
		if self.containers:
			self.container_use(found)
		return found

	def scopes(self):
		"""{container id: cgroup folder} of the containers that run."""
		found, stack = {}, [(os.path.join(self.sys, "fs", "cgroup"), 0)]
		while stack:
			folder, depth = stack.pop()
			try:
				entries = list(os.scandir(folder))
			except OSError:
				continue
			for entry in entries:
				if not entry.is_dir(follow_symlinks=False):
					continue
				match = re.fullmatch(r"(?:libpod-|docker-)?([0-9a-f]{64})(?:\.scope)?", entry.name)
				if match:
					found[match.group(1)] = entry.path
				elif depth < 5:
					stack.append((entry.path, depth + 1))
		return found

	def container_use(self, found):
		scopes = self.scopes()
		if any(i not in self.names for i in scopes):	# the program is asked only when a new container appears
			lines = self.output([self.containers, "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"]).splitlines()
			self.names = dict(line.split(None, 1) for line in lines if len(line.split()) > 1)
		for number, folder in scopes.items():
			name = self.names.get(number, "")
			run = next((r for r in found if name == r or name.startswith((r + "-", r + "_"))), None)
			if not run:
				continue
			cpu = re.search(r"^usage_usec (\d+)", self.read(folder, "cpu.stat"), re.M)
			if cpu:
				found[run]["cpu_seconds_total"] += int(cpu.group(1)) / 1e6
			io = self.read(folder, "io.stat")
			# operations are counted by the cgroup only: none for a job without a container
			for field, name in (("rbytes", "io_read_bytes_total"), ("wbytes", "io_write_bytes_total"), ("rios", "io_reads_total"), ("wios", "io_writes_total")):
				found[run][name] = found[run].get(name, 0) + sum(int(v) for v in re.findall(field + r"=(\d+)", io))
