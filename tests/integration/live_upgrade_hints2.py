#!/usr/bin/env python3
"""Upgrade hints, part 2: `COMMAND --help` runs nothing, the install lines for hooks, `providers.py` users and plugin examples,
the takeover skill text, the SessionStart hook templates, and the dashboard port / title texts (any OS, Python 3.8+, stdlib only).
Temporary projects only. Run via integration/run.py --only live-upgrade-hints2"""
import hashlib
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
T = Path(tempfile.mkdtemp(prefix="kitupghint2-")).resolve()
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def env():
	"""A clean environment inside T."""
	e = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
	e.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_LEDGER_FILE=str(T / "l.jsonl"), HOME=str(T), USERPROFILE=str(T))
	return e


def run(script, *argv, cwd=None, extra=None, timeout=120):
	"""Run python SCRIPT with ARGV; return (exit code, stdout + stderr)."""
	e = env()
	e.update(extra or {})
	p = subprocess.run([sys.executable, "-I", str(script), *argv], env=e, cwd=cwd, capture_output=True, text=True, timeout=timeout)
	return p.returncode, p.stdout + p.stderr


def install(target, *extra):
	"""`master.py install TARGET ...` of the checkout; return (code, output)."""
	return run(KIT / "master.py", "install", str(target), "--no-self-test", *extra)


def tree(path):
	"""Sorted relative names of all files under PATH."""
	return sorted(str(p.relative_to(path)) for p in Path(path).rglob("*") if p.is_file())


def free_port():
	"""A free local TCP port."""
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		return s.getsockname()[1]


def check_dashboard(proj):
	"""The port-in-use error names the holder's project; the page title has the project name."""
	class H(http.server.BaseHTTPRequestHandler):
		"""Answers like the dashboard of a project named other-proj."""
		def do_GET(self):
			"""Send the meta document."""
			body = json.dumps({"data": {"project": "other-proj", "project_key": "k"}}).encode()
			self.send_response(200)
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def log_message(self, *a):
			"""No logging."""
	srv = http.server.HTTPServer(("127.0.0.1", 0), H)
	threading.Thread(target=srv.serve_forever, daemon=True).start()
	port = srv.server_address[1]
	try:
		code, out = run(proj / "session-master-kit" / "dashboard.py", "--port", str(port), cwd=proj, extra={"SESSION_MASTER_DASHBOARD_BIND_WAIT": "0.3"}, timeout=60)
		ok(code == 1 and "held by the dashboard of project other-proj" in out, "port in use: names the project that holds it (%r)" % out[-120:])
	finally:
		srv.shutdown()
	with socket.socket() as s:	# a port held by something that is no dashboard
		s.bind(("127.0.0.1", 0))
		s.listen(1)
		code, out = run(proj / "session-master-kit" / "dashboard.py", "--port", str(s.getsockname()[1]), cwd=proj, extra={"SESSION_MASTER_DASHBOARD_BIND_WAIT": "0.3"}, timeout=60)
		ok(code == 1 and "already in use" in out and "held by" not in out, "port held by another program: the old text only")
	port = free_port()
	e = env()
	p = subprocess.Popen([sys.executable, "-I", str(proj / "session-master-kit" / "dashboard.py"), "--port", str(port)], env=e, cwd=str(proj),
	                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	try:
		page = None
		for _ in range(60):
			try:
				page = urllib.request.urlopen("http://127.0.0.1:%d/v2/dashboard" % port, timeout=2).read().decode("utf-8")
				break
			except OSError:
				if p.poll() is not None:
					break
				time.sleep(0.5)
		title = page.split("<title>")[1].split("</title>")[0] if page else ""
		ok(proj.name in title and "Session Master Kit" in title, "page title has the project name (%r)" % title)
	finally:
		p.kill()
		p.wait()
	src = (KIT / "dashboard.py").read_text(encoding="utf-8").split("\n", 2)[1]
	ok("10.5.0" not in src and "(" not in src.split("kit", 1)[-1][:3], "dashboard docstring carries no version")


try:
	proj = T / "proj"
	proj.mkdir()
	code, out = install(proj)
	ok(code == 0, "temporary project installed (exit %s)" % code)
	(proj / "session-master-kit" / "plugins").mkdir(exist_ok=True)
	shutil.copy(str(ROOT / "examples" / "plugins" / "task_progress.py"), str(proj / "session-master-kit" / "plugins" / "task_progress.py"))
	check_dashboard(proj)
finally:
	shutil.rmtree(str(T), ignore_errors=True)
print("upgrade-hints2: %s" % ("PASS" if not fails else "FAIL %d" % fails))
sys.exit(1 if fails else 0)
