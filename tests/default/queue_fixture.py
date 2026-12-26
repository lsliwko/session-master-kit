"""Fixture of the queue tests: a copy of nothing but settings, a private queue folder and machines that are local folders."""
import base64
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import types

import kit as tkit

# "ssh" to a local folder: the command line of the remote call runs with HOME in that folder. While a file "down" lies in it, the
# machine is not reachable, also for a connection that is open already.
FAKE_SSH = """import os, subprocess, sys, time
home = sys.argv[1]
down = os.path.join(home, "down")
if os.path.exists(down):
	sys.exit(255)
os.environ["HOME"] = home
p = subprocess.Popen(["sh", "-c", "exec " + sys.argv[2]])
while p.poll() is None:
	if os.path.exists(down):
		p.kill()
	time.sleep(0.05)
sys.exit(p.returncode)
"""


def load(root):
	"""The queue modules of the kit below ROOT, on a project of its own."""
	place = tkit.temp_dir("queue-home-")
	sys.path.insert(0, tkit.kit_dir(root=root))
	from smk.project.folders import HOSTS
	# A state folder named by the caller's environment would win over the test's own root: nothing may reach a real master.
	for key in ("SESSION_MASTER_DIR",) + tuple(HOSTS["master_dir_envs"]):
		os.environ.pop(key, None)
	tkit.isolate_home(place)
	os.environ.update(SESSION_MASTER_STATE_ROOT=os.path.join(place, "root"), SMK_QUEUE_DIR=os.path.join(place, "queue"),
	                  SMK_QUEUE_SETTINGS=os.path.join(place, "settings.json"), SESSION_MASTER_NO_SERVICES="1")
	tkit.load_path("smk_master_queue", tkit.kit_path("master", root=root))
	from smk.jobqueue import cli, plan, service, store
	return types.SimpleNamespace(cli=cli, plan=plan, service=service, store=store, kit=tkit.kit_dir(root=root))


class Env:
	"""A fresh queue folder and machine list."""

	def __init__(self, q):
		self.q = q

	def __enter__(self):
		self.place = tkit.temp_dir("queue-")
		os.environ["SMK_QUEUE_DIR"] = os.path.join(self.place, "queue")
		os.environ["SMK_QUEUE_SETTINGS"] = os.path.join(self.place, "settings.json")
		with open(os.path.join(self.place, "ssh.py"), "w") as f:
			f.write(FAKE_SSH)
		return self

	def __exit__(self, *exc):
		return False

	def folder(self, name):
		path = os.path.join(self.place, name)
		os.makedirs(path, exist_ok=True)
		return path

	def local(self, name, **more):
		return dict({"name": name, "local": True, "max_load": 1000, "min_mem_gb": 0, "min_disk_gb": 0}, **more)

	def remote(self, name, **more):
		home = self.folder("home-" + name)
		row = self.local(name, ssh=[sys.executable, "-I", os.path.join(self.place, "ssh.py"), home], python=sys.executable,
		                 work=os.path.join(home, "work"), **more)
		del row["local"]
		return row

	def machines(self, runners, **queue):
		with open(os.environ["SMK_QUEUE_SETTINGS"], "w") as f:
			json.dump({"machine": {"runners": runners, "queue": queue}}, f)

	def cli(self, *args):
		out = io.StringIO()
		with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
			code = self.q.cli.cli(list(args))
		return code, out.getvalue()


def _poll(link, run):
	return link.call("poll", runs={run: 0})["runs"][run]


def wait_run(link, run, seconds=30):
	"""The last poll of RUN once it no longer runs, and its log."""
	end = time.time() + seconds
	while True:
		row = _poll(link, run)
		if row["state"] != "running" or time.time() > end:
			return row, base64.b64decode(row["data"]).decode("utf-8", "replace")
		time.sleep(0.02)


def wait_text(link, run, seconds=30):
	"""The log of RUN once it has a first line."""
	end = time.time() + seconds
	while True:
		text = base64.b64decode(_poll(link, run)["data"]).decode()
		if "\n" in text or time.time() > end:
			return text
		time.sleep(0.02)


def gone(pid, seconds=5):
	end = time.time() + seconds
	while time.time() < end:
		row = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() \
			if not os.path.isdir("/proc") else _proc_state(pid)
		if not row or row.startswith("Z"):
			return True
		time.sleep(0.05)
	return False


def _proc_state(pid):
	try:
		with open("/proc/%d/stat" % pid) as f:
			return f.read().rsplit(")", 1)[1].split()[0]
	except OSError:
		return ""
