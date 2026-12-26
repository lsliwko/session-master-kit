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

SUPERVISOR = r'''
import json, os, signal, subprocess, sys, threading, time
run = sys.argv[1]
spec = json.load(open(os.path.join(run, "spec.json"), encoding="utf-8"))
log = open(os.path.join(run, "log"), "ab", buffering=0)
cap = int(spec.get("log_cap") or 5 << 20)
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
		json.dump({"code": code, "reason": reason, "ended": time.time()}, f)
	os.replace(part, os.path.join(run, "exit.json"))

def stop(proc, force):
	if os.name == "nt":
		subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
		return
	try:
		os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
	except OSError:
		pass

try:
	proc = subprocess.Popen(spec["argv"], cwd=spec["cwd"], env=spec["env"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
	                        stderr=subprocess.STDOUT, start_new_session=True)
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
while proc.poll() is None:
	if reason is None:
		reason = "cancel" if os.path.exists(os.path.join(run, "cancel")) else "timeout" if time.monotonic() > end else None
		if reason:
			write(("\n[%s: the job is ended]\n" % ("time limit" if reason == "timeout" else "cancelled")).encode())
			since = time.monotonic()
			stop(proc, False)
	elif time.monotonic() - since > spec.get("grace", 5):
		stop(proc, True)
	time.sleep(0.2)
stop(proc, True)  # nothing the job started in its group stays behind
reader.join(5)
code = proc.returncode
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
				with open("/proc/%s/stat" % name) as f:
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
		self.children, self.scope = [], own_scope()

	def run_dir(self, run):
		if not run.startswith("smk-q-") or os.path.basename(run) != run:
			raise ValueError("not a run of the queue: " + run)
		return os.path.join(self.jobs, run)

	def blob_path(self, sha):
		if len(sha) != 64 or sha.strip("0123456789abcdef"):
			raise ValueError("bad checksum")
		return os.path.join(self.cache, sha)

	def op_probe(self, req):
		self.children = [c for c in self.children if c.poll() is None]
		total, free = memory()
		try:
			load = os.getloadavg()[0]
		except (OSError, AttributeError):
			load = None	# not known: no room
		return {"os": {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux"), "cpus": os.cpu_count() or 1, "load1": load,
		        "mem_total_gb": total, "mem_free_gb": free, "disk_free_gb": shutil.disk_usage(self.work).free / 2 ** 30, "power": on_power()}

	def op_have(self, req):
		missing = []
		for sha in req["shas"]:
			try:
				os.utime(self.blob_path(sha))
			except OSError:
				missing.append(sha)
		return {"missing": missing}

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
		for rel, sha, mode in req["files"]:
			path = inside(tree, rel)
			os.makedirs(os.path.dirname(path), exist_ok=True)
			shutil.copyfile(self.blob_path(sha), path)
			os.chmod(path, mode | 0o600)
		for rel, target in req["links"]:
			path = inside(tree, rel)
			os.makedirs(os.path.dirname(path), exist_ok=True)
			os.symlink(target, path)
		env = clean(os.environ)[0]
		env.update(clean(req["env"])[0])
		# who may run the master's commands is said by the marks of who added the job, never by this machine or the service
		for name in ("SMK_AGENT_JOB", "SMK_AGENT_RUN", "SESSION_MASTER_RUN_ID", "SMK_SERVER_CHILD", "SESSION_MASTER_DASHBOARD_WRITE"):
			env.pop(name, None)
		env.update(req.get("marks") or {})
		env.update(SMK_QUEUE_RUN=req["run"], SMK_QUEUE_NAME=req["run"])
		spec = {"argv": req["argv"], "cwd": req.get("cwd") or tree, "env": env, "minutes": req["minutes"], "log_cap": req.get("log_cap"),
		        "grace": req.get("grace", 5)}
		with open(os.path.join(run, "spec.json"), "w", encoding="utf-8") as f:
			json.dump(spec, f)
		extra = {"start_new_session": True, "pass_fds": (alive.fileno(),)}
		with open(os.path.join(run, "supervisor.log"), "wb") as err:
			self.children.append(subprocess.Popen(self.scope + [sys.executable, "-I", "-c", SUPERVISOR, run], stdin=subprocess.DEVNULL,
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
		except (OSError, ValueError):
			return ("gone" if lock else "running"), None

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
		if self.state(run)[0] == "running":
			return {"running": True}
		if os.path.exists(os.path.join(folder, "fence")):	# kept for good: it stops a start that arrives late
			return {"left": False}
		self.orphans(run)
		program = req.get("containers")
		if program:
			names = [n for n in output([program, "ps", "-a", "--format", "{{.Names}}"]).split()
			         if n == run or n.startswith((run + "-", run + "_"))]
			if names:
				output([program, "rm", "-f"] + names)
		shutil.rmtree(folder, ignore_errors=True)
		return {"left": os.path.exists(folder)}

	def op_list(self, req):
		return {"runs": sorted(n for n in os.listdir(self.jobs)
		                       if n.startswith(req["prefix"]) and not os.path.exists(os.path.join(self.jobs, n, "fence")))}

	def op_prune(self, req):
		old = time.time() - req["days"] * 86400
		for entry in os.scandir(self.cache):
			try:
				if entry.stat().st_mtime < old:
					os.remove(entry.path)
			except FileNotFoundError:	# another cleaner of a shared folder was first
				pass
		return {}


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
