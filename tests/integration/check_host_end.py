"""The end of the program which hosted the master, with made-up state in a temporary folder: the process group of a fake host
which started the queue service is ended, then the service gets SIGHUP; it goes on."""
import os
import subprocess
import sys

KIT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CODE = r'''
import json, os, signal, subprocess, sys, time
sys.path.insert(0, os.path.join(sys.argv[1], "tests", "default"))
sys.path.insert(0, os.path.join(sys.argv[1], "tests"))
import queue_fixture as fx
q = fx.load(sys.argv[1])
with fx.Env(q) as env:
	with open(os.environ["SMK_QUEUE_SETTINGS"], "w") as f:
		json.dump({"machine": {"runners": [], "agents": {"enabled": True}}}, f)
	host = subprocess.Popen([sys.executable, "-I", "-c", "import os, runpy, sys, time\nsys.path.insert(0, sys.argv[1])\n"
		"import kit as tkit\ntkit.load_path('smk_master_queue', tkit.kit_path('master', root=sys.argv[2]))\nfrom smk.jobqueue import service\nservice.start(dict(os.environ))\nprint('up', flush=True)\ntime.sleep(60)",
		os.path.join(sys.argv[1], "tests"), sys.argv[1]], stdout=subprocess.PIPE, text=True, start_new_session=True,
		env=dict(os.environ, PYTHONPATH=""))
	try:
		assert host.stdout.readline().strip() == "up", "the fake host did not start the service"
		pid = q.store.read("service.json")["pid"]
		os.killpg(host.pid, signal.SIGTERM)
		host.wait(10)
		os.kill(pid, signal.SIGHUP)
		time.sleep(0.5)
		assert q.store.service_alive(), "the queue service ended with its host"
		print("service goes on")
	finally:
		q.service.stop()
'''


def host_end():
	if os.name == "nt":
		return "SKIP", "POSIX signals"
	done = subprocess.run([sys.executable, "-I", "-c", CODE, KIT], capture_output=True, text=True, timeout=600)
	return ("PASS", "") if done.returncode == 0 else ("FAIL", (done.stdout + done.stderr)[-1500:])


CHECKS = [("queue service goes on after the end of its host", host_end)]
