#!/usr/bin/env python3
"""Upgrade hints, part 2: `COMMAND --help` runs nothing, the install lines for hooks, `providers.py` users and plugin examples,
the takeover skill text, the SessionStart hook templates, and the dashboard port / title texts (any OS, Python 3.8+, stdlib only).
Temporary projects only. Usage: python3 -I test-kit-upgrade-hints2.py KIT_PROJECT_ROOT"""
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

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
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


def check_help(proj):
	"""`COMMAND --help` prints the help and runs nothing."""
	master = proj / "session-master-kit" / "master.py"
	_, ref = run(master, "help", "t-release", cwd=proj)	# the first call may create files of its own (state folder)
	before = tree(proj)
	code, out = run(master, "t-release", "--help", cwd=proj)
	ok(code == 0 and out == ref and "t-release" in out, "t-release --help = help t-release, exit 0")
	code, out2 = run(master, "t-release", "-h", cwd=proj)
	ok(code == 0 and out2 == ref, "-h as well")
	ok(tree(proj) == before, "nothing was written")
	code, out = run(master, "task-loop-check", "--help", cwd=proj)
	_, ref = run(master, "help", "task-loop-check", cwd=proj)
	ok(code == 0 and out == ref and out.count("task-loop-check [--pause") == 1 and "task_loop.stall_seconds" in out and "5-minute" not in out,
	   "plugin command: same text as help, once, no fixed 5 minutes")
	code, out = run(master, "bogus-cmd", "--help", cwd=proj)
	ok(code != 0 and "unknown command 'bogus-cmd'" in out, "an unknown command keeps its error")
	code, out = run(master, "post", "--help", cwd=proj)
	ok("t-release" not in out and code != 0, "post keeps its own handling (usage error, no help text)")


def check_templates():
	"""The Claude templates have SessionStart -> session-hook, timeout 10; Codex has it already."""
	for name, py in (("claude", "python3 -I"), ("claude.windows", "python -I"), ("codex", "python3 -I")):
		d = json.loads((KIT / "templates" / ("hooks.%s.example.json" % name)).read_text(encoding="utf-8"))
		entries = [h for e in d["hooks"].get("SessionStart", []) for h in e["hooks"]]
		ok(len(entries) == 1 and entries[0]["command"].startswith(py) and entries[0]["command"].endswith(" session-hook")
		   and entries[0]["timeout"] == 10, "%s template: SessionStart -> session-hook (timeout 10)" % name)


def check_install_lines(proj):
	"""hooks line, providers.py users, plugin states, skill text."""
	kit = proj / "session-master-kit"
	(proj / ".claude").mkdir(exist_ok=True)
	settings = proj / ".claude" / "settings.json"
	settings.write_text('{"hooks": {}}', encoding="utf-8")
	_, out = install(proj, "--dry-run")
	ok("hooks of the kit that .claude/settings.json does not have" in out and "hooks: complete" not in out, "missing hooks: the merge hint stays")
	shutil.copy(str(KIT / "templates" / "hooks.claude.example.json"), str(settings))
	_, out = install(proj, "--dry-run")
	ok("hooks: complete, nothing to merge" in out and "hooks: Claude example" not in out and "does not have" not in out, "complete hooks: no merge line")
	# providers.py users
	(kit / "providers.py").write_text("old\n")
	(kit / "plugins").mkdir(exist_ok=True)
	(kit / "plugins" / "uses.py").write_text("load('session-master-kit/providers.py')\n")
	(proj / "tools").mkdir(exist_ok=True)
	(proj / "tools" / "a.sh").write_text("python x providers.py\n")
	(proj / "tools" / ".hidden").mkdir()
	(proj / "tools" / ".hidden" / "h.py").write_text("providers.py\n")
	(proj / "tools" / "big.py").write_text("providers.py\n" + "#" * 300000)
	(proj / "tools" / "none.py").write_text("x = 1\n")
	_, out = install(proj, "--dry-run")
	warn = [l for l in out.splitlines() if l.startswith("WARNING")]
	ok(warn and "session-master-kit/plugins/uses.py" in warn[0] and "tools/a.sh" in warn[0], "WARNING names the files that load providers.py")
	ok(warn and ".hidden" not in warn[0] and "big.py" not in warn[0] and "none.py" not in warn[0], "hidden folders, large and unrelated files are left out")
	for i in range(15):
		(proj / "scripts").mkdir(exist_ok=True)
		(proj / "scripts" / ("s%02d.py" % i)).write_text("providers.py\n")
	_, out = install(proj, "--dry-run")
	warn = [l for l in out.splitlines() if l.startswith("WARNING")][0]
	ok(warn.count(".py,") + warn.count(".sh,") <= 9 and warn.count("scripts/") + warn.count("tools/") + warn.count("plugins/") <= 10, "at most 10 names")
	os.remove(str(kit / "providers.py"))
	# plugins: unknown, then known
	plugins = kit / "plugins"
	examples = [p for p in sorted((ROOT / "examples" / "plugins").glob("*.py"))][:3]
	for p in plugins.glob("*.py"):
		p.unlink()
	for p in examples:
		(plugins / p.name).write_text(p.read_text(encoding="utf-8") + "\n# local\n", encoding="utf-8")
	rec_files = lambda: list(T.rglob("plugin-examples.json"))
	for f in rec_files():
		f.unlink()
	_, out = install(proj, "--dry-run")
	ok(all("%s [unknown" % p.name in out for p in examples) and not rec_files(), "no record yet: unknown; --dry-run writes no record")
	_, out = install(proj)
	ok(all("%s [unknown" % p.name in out for p in examples) and len(rec_files()) == 1, "real install: unknown now, record written")
	rec = json.loads(rec_files()[0].read_text(encoding="utf-8"))
	ok(rec.get(examples[0].name) == hashlib.sha256(examples[0].read_bytes()).hexdigest(), "the record holds the hash of the shipped example")
	# the previous example = the installed file for plugin 0; plugin 1 recorded differently (local edits); plugin 2 not in the record
	rec[examples[0].name] = hashlib.sha256((plugins / examples[0].name).read_bytes()).hexdigest()
	rec[examples[1].name] = "0" * 64
	del rec[examples[2].name]
	rec_files()[0].write_text(json.dumps(rec), encoding="utf-8")
	before = {p.name: p.read_bytes() for p in plugins.glob("*.py")}
	_, out = install(proj)
	ok("%s [equals the example of the previous install" % examples[0].name in out, "plugin equal to the previous example: can be copied")
	ok("%s [has local edits" % examples[1].name in out, "plugin that differs from the previous example: local edits")
	ok("%s [unknown" % examples[2].name in out, "plugin without record entry: unknown")
	ok(before == {p.name: p.read_bytes() for p in plugins.glob("*.py")}, "plugins are never overwritten")
	# takeover skill text
	skills = [p for p in proj.rglob("SKILL.md") if "session-master" in str(p)]
	texts = [p.read_text(encoding="utf-8") for p in skills]
	ok(texts and all("`file-locks`" in t and "`lock-files`" not in t for t in texts), "takeover skills name file-locks (%d files)" % len(texts))


def check_docstring_versions():
	"""No module of the kit has a version number (N.N.N) in the first line of its docstring."""
	import ast
	import re
	bad = []
	for f in sorted(KIT.rglob("*.py")):
		doc = ast.get_docstring(ast.parse(f.read_text(encoding="utf-8")), clean=False) or ""
		if re.search(r"\d+\.\d+\.\d+", doc.split("\n", 1)[0]):
			bad.append(f.name)
	ok(not bad, "no first docstring line with a version number %s" % bad)


def check_help_version():
	"""The help of master.py, dashboard.py and kit_cli.py shows the version of the VERSION file."""
	copy = T / "vcopy" / "session-master-kit"
	shutil.copytree(str(KIT), str(copy), ignore=shutil.ignore_patterns("__pycache__", ".state"))
	(copy / "VERSION").write_text("99.9.9\n", encoding="utf-8")
	for name in ("master.py", "dashboard.py", "kit_cli.py"):
		code, out = run(copy / name, "--help", cwd=str(T / "vcopy"))
		ok(code == 0 and out.startswith("Session Master Kit 99.9.9\n"), "%s --help starts with the version line from VERSION" % name)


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
	check_templates()
	check_docstring_versions()
	check_help_version()
	proj = T / "proj"
	proj.mkdir()
	code, out = install(proj)
	ok(code == 0, "temporary project installed (exit %s)" % code)
	(proj / "session-master-kit" / "plugins").mkdir(exist_ok=True)
	shutil.copy(str(ROOT / "examples" / "plugins" / "task_progress.py"), str(proj / "session-master-kit" / "plugins" / "task_progress.py"))
	check_help(proj)
	check_install_lines(proj)
	check_dashboard(proj)
finally:
	shutil.rmtree(str(T), ignore_errors=True)
print("upgrade-hints2: %s" % ("PASS" if not fails else "FAIL %d" % fails))
sys.exit(1 if fails else 0)
