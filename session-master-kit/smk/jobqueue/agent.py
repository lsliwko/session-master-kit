"""The part of the job queue that runs on a machine. The service sends this source (after smk/project/agent_env.py, whose `clean` it
uses) over one connection and then one JSON request per line; every request but "blob" gets one JSON reply line ("read": followed
by the bytes). Standard library only, no imports of the kit.

A run lives in WORK/jobs/RUN/: tree/ (the job's folder), spec.json, log, pgid, exit.json and alive (a lock held by the supervisor
from before its start until its end) and, for a run given up before it started, fence. WORK/cache/ keeps file contents by their SHA-256, so that a later copy sends changes only."""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

WINDOWS = os.name == "nt"
if WINDOWS:
	import msvcrt
else:
	import fcntl

clean = globals().get("clean")	# of smk/project/agent_env.py, sent before this source
prune_cache, end_named, look_at = globals().get("prune_cache"), globals().get("end_named"), globals().get("look_at")	# of agent_care.py, sent before this source too

SUPERVISOR = r'''
import json, os, signal, subprocess, sys, threading, time
run = sys.argv[1]
spec = json.load(open(os.path.join(run, "spec.json"), encoding="utf-8"))
log = open(os.path.join(run, "log"), "ab", buffering=0)
cap = int(spec.get("log_cap") or 5 << 20)
background = spec.get("background")
size, tail, lock = [0], [b""], threading.Lock()

def write(data):
	with lock:
		room = max(cap - size[0], 0)
		if room:
			log.write(data[:room])
			size[0] += len(data[:room])
		if len(data) > room:
			tail[0] = (tail[0] + data[room:])[-65536:]

def pump(pipe):
	while True:
		data = pipe.read1(65536)
		if not data:
			return
		write(data)

def done(code, reason):
	if tail[0]:
		log.write(b"\n[log cut here; the last part follows]\n" + tail[0])
	part = os.path.join(run, "exit.part")
	with open(part, "w", encoding="utf-8") as f:
		json.dump({"code": code, "reason": reason, "ended": time.time(), "use": used()}, f)
	os.replace(part, os.path.join(run, "exit.json"))

def used():
	"""{cpu_s, mem_gb, read_mb, write_mb} of the run. A job in a container leaves the lines of its cgroup (cpu.stat, memory.peak,
	io.stat) in tree/.smk-usage; without one the process times of what was started here count."""
	found = {}
	try:
		with open(os.path.join(spec["tree"], ".smk-usage"), encoding="utf-8", errors="replace") as f:
			for line in f.read(65536).split("\n"):
				words = line.split()
				if len(words) == 2 and words[0] == "usage_usec":
					found["cpu_s"] = int(words[1]) / 1e6
				elif len(words) == 2 and words[0] == "memory_peak":
					found["mem_gb"] = int(words[1]) / 2 ** 30
				else:
					for key, name, unit in (("rbytes=", "read_mb", 2 ** 20), ("wbytes=", "write_mb", 2 ** 20), ("rios=", "read_ops", 1), ("wios=", "write_ops", 1)):
						for word in words:
							if word.startswith(key):
								found[name] = found.get(name, 0) + int(word[len(key):]) / unit
	except (OSError, ValueError, KeyError):
		pass
	if not found and os.name != "nt":
		import resource
		row = resource.getrusage(resource.RUSAGE_CHILDREN)
		found = {"cpu_s": row.ru_utime + row.ru_stime, "mem_gb": row.ru_maxrss / (2 ** 30 if sys.platform == "darwin" else 2 ** 20),
		         "read_mb": row.ru_inblock / 2048, "write_mb": row.ru_oublock / 2048}
	return {k: round(v, 3) for k, v in found.items()}

def stop(proc, force):
	if os.name == "nt":
		subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
		return
	try:
		os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
	except OSError:
		pass

def ended():
	"""True when the leader of the job's group has ended. Where the system can tell it leaves it unreaped, so that the number of the
	group cannot go to another program before the last signal."""
	if hasattr(os, "waitid"):
		return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is not None
	return proc.poll() is not None

def lower():
	"""A background job: the lowest processor priority, and the first the kernel ends when memory is gone."""
	try:
		os.nice(19)
	except OSError:	# refused where the service itself already runs at the lowest priority
		pass
	try:
		with open("/proc/self/oom_score_adj", "w") as f:
			f.write("1000")
	except OSError:
		pass

def short_of_memory():
	"""The reason when the machine is short of memory and this is the youngest background run there, else None."""
	rows = {}
	try:
		with open("/proc/meminfo") as f:
			rows = dict((line.split(":")[0], int(line.split()[1])) for line in f if len(line.split()) > 1)
		free = rows["MemAvailable"] / 1048576
	except (OSError, KeyError, ValueError, IndexError):
		return None
	stall = 0.0
	try:
		with open("/proc/pressure/memory") as f:
			stall = float(next(l for l in f if l.startswith("full")).split("avg10=")[1].split()[0])
	except (OSError, StopIteration, ValueError, IndexError):
		pass
	if free >= background["min_free_gb"] and stall < 10 or background.get("hold"):
		return None	# a held place runs nothing here: ending it frees no memory and gives away room that is in use
	jobs, mine = os.path.dirname(run), os.path.getmtime(os.path.join(run, "spec.json"))
	for name in os.listdir(jobs):
		other = os.path.join(jobs, name)
		try:
			if other == run or os.path.exists(os.path.join(other, "exit.json")) or os.path.getmtime(os.path.join(other, "spec.json")) <= mine:
				continue
			with open(os.path.join(other, "spec.json"), encoding="utf-8") as f:
				spec = json.load(f)
				younger = spec.get("background") if isinstance(spec, dict) else None
				if isinstance(younger, dict) and not younger.get("hold"):
					return None	# a younger one goes first
		except (OSError, ValueError):
			pass
	return "evicted: the machine was short of memory (%.1f GB free, pressure %.0f %%)" % (free, stall)

def oom_kills():
	"""How many processes of this run's control group the kernel has ended for lack of memory, or None where it does not tell."""
	try:
		path = background.get("oom_events")
		if not path:
			with open("/proc/self/cgroup") as f:
				path = "/sys/fs/cgroup%s/memory.events" % next(l for l in f if l.startswith("0::"))[3:].strip().rstrip("/")
		with open(path) as f:
			return int(dict(l.split() for l in f)["oom_kill"])
	except (OSError, StopIteration, KeyError, ValueError):
		return None

def drop_containers():
	"""The containers of this run only: they carry its name."""
	program, name = background.get("containers"), os.path.basename(run)
	if not program:
		return
	try:
		names = subprocess.run([program, "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=30).stdout.split()
		names = [n for n in names if n == name or n.startswith((name + "-", name + "_"))]
		if names:
			subprocess.run([program, "rm", "-f"] + names, capture_output=True, timeout=60)
	except (OSError, subprocess.SubprocessError):
		pass

if any(os.path.exists(os.path.join(run, name)) for name in ("cancel", "fence")):
	done(130, "cancel")
	sys.exit(0)
killed = oom_kills() if background else None
try:
	proc = subprocess.Popen(spec["argv"], cwd=spec["cwd"], env=spec["env"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
	                        stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=lower if background and os.name != "nt" else None)
except (OSError, ValueError) as ex:
	write(("cannot start: %s\n" % ex).encode())
	done(127, None)
	sys.exit(0)
with open(os.path.join(run, "pgid"), "w") as f:
	f.write(str(proc.pid))
reader = threading.Thread(target=pump, args=(proc.stdout,), daemon=True)
reader.start()
end = time.monotonic() + float(spec["minutes"]) * 60
reason, since = None, 0.0
watched = time.monotonic()
while not ended():
	if reason is None and background and time.monotonic() - watched >= float(background.get("every", 5)):
		watched = time.monotonic()
		reason = short_of_memory()
		if reason:
			write(("\n[%s]\n" % reason).encode())
			since = time.monotonic()
			stop(proc, False)
			drop_containers()
	if reason is None:
		reason = "cancel" if os.path.exists(os.path.join(run, "cancel")) else "timeout" if time.monotonic() > end else None
		if reason:
			write(("\n[%s: the job is ended]\n" % ("time limit" if reason == "timeout" else "cancelled")).encode())
			since = time.monotonic()
			stop(proc, False)
			if reason == "cancel" and background:
				drop_containers()
	elif time.monotonic() - since > spec.get("grace", 5):
		stop(proc, True)
	time.sleep(0.2)
stop(proc, True)  # nothing the job started in its group stays behind
proc.wait()
reader.join(5)
code = proc.returncode
# the kernel can be quicker than the watch above
if reason is None and killed is not None and code in (-9, 137) and (oom_kills() or 0) > killed:
	reason = "evicted: the kernel ended it for lack of memory"
done(128 - code if code < 0 else code, reason)
'''


def lock_alive(path):
	"""Open PATH and take its lock; return the open file, or None while another process holds it."""
	f = open(path, "a+b")
	try:
		if WINDOWS:
			f.seek(0)
			msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
		else:
			fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
	except OSError:
		f.close()
		return None
	return f


def pressure():
	"""{psi_cpu, psi_io, psi_memory}: the share of the last 10 s in which some task waited for it, where the system tells (Linux)."""
	found = {}
	for key, name in (("psi_cpu", "cpu"), ("psi_io", "io"), ("psi_memory", "memory")):
		try:
			with open("/proc/pressure/" + name) as f:
				found[key] = float(next(l for l in f if l.startswith("some")).split("avg10=")[1].split()[0])
		except (OSError, StopIteration, ValueError, IndexError):
			pass
	return found


def output(args):
	"""The output of a system command, "" when it cannot run."""
	try:
		return subprocess.run(args, capture_output=True, text=True, timeout=20, errors="replace").stdout
	except (OSError, subprocess.SubprocessError):
		return ""


def memory():
	"""(total, available) memory in GB; None where the system does not tell."""
	try:
		if os.path.exists("/proc/meminfo"):
			with open("/proc/meminfo") as f:
				rows = dict((line.split(":")[0], int(line.split()[1])) for line in f if len(line.split()) > 1)
			return rows["MemTotal"] / 1048576, rows["MemAvailable"] / 1048576
		if sys.platform == "darwin":
			total = int(output(["/usr/sbin/sysctl", "-n", "hw.memsize"]))
			text = output(["/usr/bin/vm_stat"]).splitlines()
			page = int(text[0].split("page size of")[1].split()[0])
			pages = sum(int(line.split(":")[1].strip(" .")) for line in text[1:]
			            if line.split(":")[0] in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"))
			return total / 2 ** 30, pages * page / 2 ** 30
	except (OSError, ValueError, KeyError, IndexError):
		pass
	return None, None


def on_power():
	"""False only when the system says that it runs from a battery."""
	if sys.platform == "darwin":
		return "'Battery Power'" not in output(["/usr/bin/pmset", "-g", "batt"])
	mains, root = [], "/sys/class/power_supply"
	try:
		for name in os.listdir(root):
			with open(os.path.join(root, name, "type")) as f:
				if f.read().strip() != "Mains":
					continue
			with open(os.path.join(root, name, "online")) as f:
				mains.append(f.read().strip() == "1")
	except OSError:
		return True
	return not mains or any(mains)


def own_scope():
	"""The words that start a program outside the log-in session, where systemd would else end it with the connection; [] elsewhere."""
	words = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--"]
	if not sys.platform.startswith("linux") or not shutil.which(words[0]):
		return []
	try:
		return words if subprocess.run(words + ["true"], capture_output=True, timeout=20).returncode == 0 else []
	except (OSError, subprocess.SubprocessError):
		return []


def group_members(group):
	"""The ids of the processes in the process group GROUP."""
	found = []
	if os.path.exists("/proc/self/stat"):
		for name in filter(str.isdigit, os.listdir("/proc")):
			try:
				with open("/proc/%s/stat" % name, errors="replace") as f:	# a program names itself with any bytes
					if int(f.read().rsplit(")", 1)[1].split()[2]) == group:
						found.append(int(name))
			except (OSError, ValueError, IndexError):
				pass
		return found
	for line in output(["/bin/ps", "-A", "-o", "pid=", "-o", "pgid="]).split("\n"):
		parts = line.split()
		if len(parts) == 2 and parts[1] == str(group):
			found.append(int(parts[0]))
	return found


def inside(root, rel):
	"""The path REL below ROOT; ValueError for anything that leads elsewhere, also through a link."""
	path = os.path.normpath(os.path.join(root, rel))
	real = os.path.realpath(os.path.dirname(path))
	if os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/") or not (real + os.sep).startswith(os.path.realpath(root) + os.sep):
		raise ValueError("path leads out of the job folder: " + rel)
	return path


class Machine:
	def __init__(self, work):
		if WINDOWS:	# no lock that lasts as long as the run: a running job would look ended
			raise RuntimeError("this machine runs Windows: the queue cannot tell surely whether a job still runs there, so it takes no "
			                   "job (use a Linux or macOS machine)")
		self.work = os.path.abspath(os.path.expanduser(work))
		self.jobs, self.cache = os.path.join(self.work, "jobs"), os.path.join(self.work, "cache")
		for folder in (self.work, self.jobs, self.cache):
			os.makedirs(folder, mode=0o700, exist_ok=True)
		self.children, self.scope, self.sampler = [], own_scope(), None
		self.pinned = set()	# the files of the copy under way: asked for, the run not yet made

	def run_dir(self, run):
		if not run.startswith("smk-q-") or os.path.basename(run) != run:
			raise ValueError("not a run of the queue: " + run)
		return os.path.join(self.jobs, run)

	def blob_path(self, sha):
		if len(sha) != 64 or sha.strip("0123456789abcdef"):
			raise ValueError("bad checksum")
		return os.path.join(self.cache, sha)

	def op_sample(self, req):
		if self.sampler is None:	# Sampler of sampler.py, sent before this source
			self.sampler = globals()["Sampler"](self.jobs, req.get("containers"))
		self.sampler.works = req.get("works") or {}
		return {"sample": self.sampler.take()}

	def op_probe(self, req):
		self.children = [c for c in self.children if c.poll() is None]
		total, free = memory()
		try:
			load = os.getloadavg()[0]
		except (OSError, AttributeError):
			load = None	# not known: no room
		return {"os": {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux"), "cpus": os.cpu_count() or 1, "load1": load,
		        "mem_total_gb": total, "mem_free_gb": free, "disk_free_gb": shutil.disk_usage(self.work).free / 2 ** 30, "power": on_power(), **pressure(),
		        "cgroup2": os.path.exists("/sys/fs/cgroup/cgroup.controllers"), "run_mem_gb": self.background_mem()}

	def background_mem(self):
		"""{run: GB} that the processes of each running background run hold of their own now (Linux; what containers hold is not seen)."""
		groups = {}
		for run in os.listdir(self.jobs):
			folder = os.path.join(self.jobs, run)
			try:
				if os.path.exists(os.path.join(folder, "exit.json")):
					continue
				with open(os.path.join(folder, "spec.json"), encoding="utf-8") as f:
					if not json.load(f).get("background"):
						continue
				with open(os.path.join(folder, "pgid")) as f:
					groups[int(f.read())] = run
			except (OSError, ValueError):
				pass
		held = {}
		for pid in os.listdir("/proc") if groups and os.path.isdir("/proc") else ():
			try:
				with open("/proc/%s/stat" % pid, errors="replace") as f:
					run = groups.get(int(f.read().rsplit(")", 1)[1].split()[2]))
				if run:
					# pages of this process alone: what a fork shares is in no such count; without the file nothing counts
					with open("/proc/%s/smaps_rollup" % pid) as f:
						kb = sum(int(line.split()[1]) for line in f if line.startswith("Private_Dirty:"))
					held[run] = held.get(run, 0) + kb / 2 ** 20
			except (OSError, ValueError, IndexError):
				pass
		return {run: round(gb, 3) for run, gb in held.items()}

	def op_bench(self, req):
		"""A short measure of this machine: speed of one processor (1 = 20 million simple steps a second) and the time of one
		small synced write on the disk of the home folder."""
		began = time.perf_counter()
		total = 0
		for number in range(2000000):
			total += number & 7
		speed = 0.1 / (time.perf_counter() - began)
		handle, path = tempfile.mkstemp(prefix=".smk-bench-", dir=os.path.expanduser("~"))
		try:
			began = time.perf_counter()
			for _ in range(40):
				os.write(handle, b"x" * 4096)
				os.fsync(handle)
			sync_ms = (time.perf_counter() - began) * 25
		finally:
			os.close(handle)
			os.remove(path)
		return {"speed": round(speed, 2), "sync_ms": round(sync_ms, 2)}

	def op_have(self, req):
		self.pinned, missing = set(req["shas"]), []
		for sha in req["shas"]:
			try:
				os.utime(self.blob_path(sha))
			except OSError:
				missing.append(sha)
		disk = shutil.disk_usage(self.work)
		return {"missing": missing, "free_gb": disk.free / 2 ** 30, "total_gb": disk.total / 2 ** 30}

	def op_blob(self, req):
		path, left, check = self.blob_path(req["sha"]), req["size"], hashlib.sha256()
		handle, part = tempfile.mkstemp(prefix=req["sha"] + ".", suffix=".part", dir=self.cache)	# others may write the same file
		try:
			with os.fdopen(handle, "wb") as f:
				while left:
					data = sys.stdin.buffer.read(min(left, 1 << 20))
					if not data:
						raise EOFError
					left -= len(data)
					check.update(data)
					f.write(data)
			if check.hexdigest() == req["sha"]:
				os.replace(part, path)
		finally:
			if os.path.exists(part):
				os.remove(part)

	def op_start(self, req):
		run = self.run_dir(req["run"])
		os.mkdir(run, 0o700)	# fails for a run that was already started
		alive = lock_alive(os.path.join(run, "alive"))	# held from here to the end of the supervisor: a start under way shows
		if not alive or os.path.exists(os.path.join(run, "fence")):
			raise RuntimeError("the run was given up before it started")
		tree = os.path.join(run, "tree")
		os.mkdir(tree)
		try:
			for rel, sha, mode in req["files"]:
				path = inside(tree, rel)
				os.makedirs(os.path.dirname(path), exist_ok=True)
				shutil.copyfile(self.blob_path(sha), path)
				os.chmod(path, mode | 0o600)
			for rel, target in req["links"]:
				path = inside(tree, rel)
				os.makedirs(os.path.dirname(path), exist_ok=True)
				os.symlink(target, path)
		finally:
			self.pinned = set()
		env = clean(os.environ)[0]
		env.update(clean(req["env"])[0])
		# who may run the master's commands is said by the marks of who added the job, never by this machine or the service
		for name in ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SMK_SERVER_CHILD", "SESSION_MASTER_DASHBOARD_WRITE"):
			env.pop(name, None)
		env.update(req.get("marks") or {})
		env.update(SMK_QUEUE_RUN=req["run"], SMK_QUEUE_NAME=req["run"])
		background, scope = req.get("background"), self.scope
		env.pop("SMK_QUEUE_CLASS", None)
		if background:	# a job that starts containers gives them the weights itself
			env.update(SMK_QUEUE_CLASS="background", SMK_QUEUE_MEM_GB="%g" % background["mem_gb"])
			if scope:
				scope = scope[:-1] + ["-p", "CPUWeight=1", "--"]
		spec = {"argv": req["argv"], "cwd": req.get("cwd") or tree, "env": env, "minutes": req["minutes"], "log_cap": req.get("log_cap"),
		        "grace": req.get("grace", 5), "background": background, "tree": tree}
		with open(os.path.join(run, "spec.json"), "w", encoding="utf-8") as f:
			json.dump(spec, f)
		extra = {"start_new_session": True, "pass_fds": (alive.fileno(),)}
		with open(os.path.join(run, "supervisor.log"), "wb") as err:
			self.children.append(subprocess.Popen(scope + [sys.executable, "-I", "-c", SUPERVISOR, run], stdin=subprocess.DEVNULL,
			                                      stdout=err, stderr=err, **extra))
		alive.close()	# the supervisor's copy keeps the lock
		return {}

	def state(self, run):
		"""("none" | "running" | "done" | "gone", exit record). gone = it ended without leaving a result."""
		folder = self.run_dir(run)
		if not os.path.exists(os.path.join(folder, "spec.json")):
			return "none", None
		lock = lock_alive(os.path.join(folder, "alive"))
		if lock:
			lock.close()
		try:
			with open(os.path.join(folder, "exit.json"), encoding="utf-8") as f:
				return "done", json.load(f)
		except (FileNotFoundError, ValueError):
			return ("gone" if lock else "running"), None
		except OSError:
			return "starting", None	# retry without advancing the job or removing its files

	def fence(self, run):
		"""State of a RUN whose start got no answer, like state(). A start under way is "starting"; one that has not begun is
		stopped for good ("none"): its folder is taken, so a late request fails."""
		folder = self.run_dir(run)
		try:
			os.mkdir(folder, 0o700)
		except FileExistsError:
			pass
		spec = os.path.join(folder, "spec.json")
		lock = lock_alive(os.path.join(folder, "alive"))
		if not lock:
			return ("running" if os.path.exists(spec) else "starting"), None
		with lock:
			if not os.path.exists(spec):
				open(os.path.join(folder, "fence"), "w").close()
				return "none", None
		return self.state(run)

	def clear_containers(self, program, run):
		"""Only a successful listing proves that this run left no containers."""
		def names():
			rows = subprocess.run([program, "ps", "-a", "--format", "{{.Names}}"], capture_output=True,
			                      text=True, check=True, timeout=20).stdout.split()
			return [n for n in rows if n == run or n.startswith((run + "-", run + "_"))]
		found = names()
		if found:
			subprocess.run([program, "rm", "-f"] + found, capture_output=True, check=True, timeout=20)
			if names():
				raise OSError("containers still present for " + run)

	def op_poll(self, req):
		answer = {}
		for run, offset in req["runs"].items():
			state, result = self.fence(run) if run in req.get("fence", ()) else self.state(run)
			data = b""
			try:
				with open(os.path.join(self.run_dir(run), "log"), "rb") as f:
					f.seek(offset)
					data = f.read(1 << 19)
			except OSError:
				pass
			if state == "done" and len(data) == 1 << 19:
				state = "running"	# the rest of the log comes with the next look
			answer[run] = {"state": state, "result": result, "data": base64.b64encode(data).decode(), "offset": offset + len(data)}
		return {"runs": answer}

	def op_outs(self, req):
		tree, found = os.path.join(self.run_dir(req["run"]), "tree"), []
		for rel in req["paths"]:
			path = inside(tree, rel)
			walk = [(os.path.dirname(path), [], [os.path.basename(path)])] if os.path.isfile(path) else os.walk(path)
			for folder, _, names in walk:
				for name in names:
					full = os.path.join(folder, name)
					if os.path.isfile(full) and not os.path.islink(full):
						st = os.stat(full)
						found.append([os.path.relpath(full, tree).replace(os.sep, "/"), st.st_size, st.st_mode & 0o777])
		return {"files": found}

	def op_read(self, req):
		with open(inside(os.path.join(self.run_dir(req["run"]), "tree"), req["path"]), "rb") as f:
			f.seek(req["offset"])
			data = f.read(1 << 20)
		return {"size": len(data)}, data

	def op_kill(self, req):
		folder = self.run_dir(req["run"])
		if os.path.isdir(folder):
			open(os.path.join(folder, "cancel"), "w").close()
		return {}

	def orphans(self, run):
		"""End what is left of a run whose supervisor is gone: only processes of its group that carry its name."""
		try:
			with open(os.path.join(self.run_dir(run), "pgid")) as f:
				group = int(f.read())
		except (OSError, ValueError):
			return
		if WINDOWS or group <= 1:
			return
		for pid in group_members(group):
			try:
				with open("/proc/%d/environ" % pid, "rb") as f:
					env = f.read().decode(errors="replace").split("\0")
			except OSError:
				env = output(["/bin/ps", "eww", "-o", "command=", "-p", str(pid)]).split()
			if "SMK_QUEUE_RUN=" + run in env:
				try:
					os.kill(pid, 9)
				except OSError:
					pass

	def op_remove(self, req):
		"""Remove one run that has ended: its processes, its containers and its folder."""
		run = req["run"]
		folder = self.run_dir(run)
		if self.state(run)[0] in ("running", "starting"):
			return {"running": True}
		if os.path.exists(os.path.join(folder, "fence")):	# kept for good: it stops a start that arrives late
			return {"left": False}
		self.orphans(run)
		program = req.get("containers")
		if program:
			self.clear_containers(program, run)
		shutil.rmtree(folder, ignore_errors=True)
		return {"left": os.path.exists(folder)}

	def op_list(self, req):
		return {"runs": sorted(n for n in os.listdir(self.jobs)
		                       if n.startswith(req["prefix"]) and not os.path.exists(os.path.join(self.jobs, n, "fence")))}

	def op_prune(self, req):
		"""Keep the file cache within its limits (prune_cache of agent_care.py, sent before this source)."""
		prune_cache(self.work, self.cache, req["days"], req.get("free_gb"), req.get("cache_gb"), self.pinned)
		return {"free_gb": shutil.disk_usage(self.work).free / 2 ** 30} if req.get("free_gb") else {}

	def op_clock(self, req):
		return {"now": time.time()}

	def op_end(self, req):
		why = end_named(req["name"], req["age"], req.get("containers"), ended=req.get("ended", 0), live=req.get("live") or (),
		                seen=req.get("seen"), now=req.get("now"), slack=req.get("slack", 0))
		return {"left": bool(why), "why": why}

	def op_watch(self, req):
		return {"groups": look_at(req["groups"], req.get("seen") or {}, req.get("now"), req.get("slack", 0))}


def serve():
	machine = None
	for line in iter(sys.stdin.buffer.readline, b""):
		req, data = json.loads(line), None
		try:
			if req["op"] == "hello":
				machine, answer = Machine(req["work"]), {}
			else:
				answer = getattr(machine, "op_" + req["op"])(req)
			if answer is None:
				continue
			if isinstance(answer, tuple):
				answer, data = answer
		except Exception as ex:
			answer = {"error": "%s: %s" % (type(ex).__name__, ex)}
		sys.stdout.buffer.write(json.dumps(answer).encode() + b"\n" + (data or b""))
		sys.stdout.buffer.flush()


serve()
