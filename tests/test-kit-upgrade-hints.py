#!/usr/bin/env python3
"""`who` writes nothing, an unnamed elected master has a readable label in `status`, and `install` names plugins that differ from the
checkout's examples and the running dashboard and task loop of the target (any OS, Python 3.8+, stdlib only). Temporary projects only.
Usage: python3 -I test-kit-upgrade-hints.py KIT_PROJECT_ROOT"""
import contextlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
KIT = ROOT / "session-master-kit"
T = Path(tempfile.mkdtemp(prefix="kitupghint-")).resolve()
fails = 0


def ok(cond, what):
	"""Print PASS/FAIL for one check and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1


def load():
	"""Load the kit's master module with its state files inside T."""
	spec = importlib.util.spec_from_file_location("upghint_master", KIT / "master.py")
	mod = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = mod
	spec.loader.exec_module(mod)
	return mod


def snapshot(files):
	"""Bytes (or None) of each of FILES."""
	return [Path(f).read_bytes() if Path(f).exists() else None for f in files]


def run_cmd(M, *argv):
	"""Run master main() with ARGV; return (exit code, output)."""
	out, code = io.StringIO(), 0
	with patch.object(sys, "argv", ["master.py", *argv]), contextlib.redirect_stdout(out):
		try:
			M.main()
		except SystemExit as ex:
			code = ex.code if isinstance(ex.code, int) else (0 if ex.code is None else 1)
	return code, out.getvalue()


def check_who():
	"""who with no live master: prints the candidate, writes nothing; who --me claims; status shows the label."""
	M = load()
	state = T / "who"
	state.mkdir()
	paths = dict(LOCK=str(state / "master.json"), FENCE_FILE=str(state / "fence"), GUARD=str(state / "guard"), REPO=str(state))
	with patch.multiple(M, **paths), patch.dict(os.environ, {"MASTER_LEDGER_FILE": str(state / "l.jsonl")}), \
	     patch.object(M, "proc_row", return_value={"start": "s1"}), patch.object(M, "proc_start_time", return_value="s1"), \
	     patch.object(M, "repo_sessions", return_value=[(1, 4567)]), patch.object(M, "session_pid", return_value=4567):
		M.write_lock({"pid": 111, "lstart": "old", "name": "gone", "fence_token": 5})
		with patch.object(M, "owner_state", side_effect=lambda lk: "dead" if lk.get("pid") == 111 else "alive"):
			files = [paths["LOCK"], paths["FENCE_FILE"], paths["GUARD"]]
			before = snapshot(files)
			code, out = run_cmd(M, "who")
			ok(code == 3 and "UNNAMED pid 4567" in out, "who names the would-be elected session, exit 3 (%r)" % out[:80])
			ok(snapshot(files) == before, "who leaves master.json, the fence counter and the guard file unchanged")
			with patch.object(M, "claim") as claim:
				code, out = run_cmd(M, "who", "--me", "me-name")
				ok(claim.call_args == (("me-name",),) or claim.call_args[0] == ("me-name",), "who --me NAME claims when the caller is the candidate")
			ok(snapshot(files) == before, "who --me with a mocked claim still writes nothing itself")
			lk = M.live_lock()
			ok(lk and lk.get("elected") and M.read_lock().get("elected") and Path(paths["FENCE_FILE"]).exists(), "live_lock() elects and records as before")
			code, out = run_cmd(M, "status")
			ok("master: UNNAMED pid 4567" in out and "master: None" not in out, "status shows the label of an unnamed elected master")
			M.write_lock({"pid": 4567, "lstart": "s1", "name": "m", "fence_token": 9, "previous": [{"name": None, "pid": 8, "since": "x"}]})
			code, out = run_cmd(M, "status")
			ok("older: UNNAMED pid 8" in out, "status shows the label of an unnamed older session")


def start_idle(word):
	"""Start a process whose command line contains WORD; return it."""
	return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", word])


def install(target, *extra):
	"""Run `master.py install TARGET --dry-run ...` from the checkout; return the output."""
	env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
	env.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_LEDGER_FILE=str(T / "l2.jsonl"), HOME=str(T), USERPROFILE=str(T))
	p = subprocess.run([sys.executable, "-I", str(KIT / "master.py"), "install", str(target), "--dry-run", *extra], env=env,
	                   capture_output=True, text=True, timeout=120)
	return p.stdout + p.stderr


def check_install():
	"""install names differing plugins and running dashboard / task loop of the target."""
	target = T / "proj"
	kit, plugins = target / "session-master-kit", target / "session-master-kit" / "plugins"
	(kit / ".state" / "plugins" / "task_progress").mkdir(parents=True)
	plugins.mkdir()
	examples = sorted((ROOT / "examples" / "plugins").glob("*.py"))
	same, other = examples[0], examples[1]
	shutil.copy(str(same), str(plugins / same.name))
	(plugins / other.name).write_text(other.read_text(encoding="utf-8") + "\n# local change\n", encoding="utf-8")
	(plugins / "only_here.py").write_text("x = 1\n")
	out = install(target)
	ok(other.name in out and "older example or a local change" in out and "--diff" in out, "install names the differing plugin and a compare command")
	ok(same.name + ":" not in out and "only_here.py" not in out, "identical and project-only plugins are not named")
	ok((plugins / other.name).read_text(encoding="utf-8").endswith("# local change\n"), "plugins stay untouched")
	diff = subprocess.run([sys.executable, "-I", str(KIT / "installer.py"), "--diff", str(plugins / other.name), str(other)], capture_output=True, text=True)
	ok(diff.returncode == 1 and "-# local change" in diff.stdout, "installer.py --diff shows the difference, exit 1")
	shutil.rmtree(str(plugins))
	plugins.mkdir()
	ok("differ from examples" not in install(target), "no line when nothing differs")
	out = install(target)
	ok("dashboard (pid" not in out and "task loop (pid" not in out, "no process line when nothing runs")
	# running dashboard (fake meta endpoint) and task loop
	spec = importlib.util.spec_from_file_location("upghint_pc", KIT / "platform_compat.py")
	PC = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(PC)
	version = {"v": "11.0.0"}

	class H(http.server.BaseHTTPRequestHandler):
		"""Answers /api/v2/meta like a dashboard of the test project."""
		def do_GET(self):
			"""Send the meta document."""
			body = json.dumps({"data": {"project_key": PC.folder_key(str(target)), "kit_version": version["v"]}}).encode()
			self.send_response(200)
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

		def log_message(self, *a):
			"""No logging."""
	srv = http.server.HTTPServer(("127.0.0.1", 0), H)
	threading.Thread(target=srv.serve_forever, daemon=True).start()
	port = srv.server_address[1]
	dash, loop = start_idle("dashboard.py"), start_idle("task-loop")
	try:
		(kit / ".state" / ("dashboard-%d.pid" % port)).write_text(str(dash.pid))
		(kit / ".state" / "plugins" / "task_progress" / "task-loop.pid.json").write_text(json.dumps({"pid": loop.pid}))
		out = install(target)
		ok("keeps the old code" in out and "--stop" in out and "kit_cli.py" in out, "an old dashboard: keeps the old code, restart commands named")
		ok("task loop (pid %d)" % loop.pid in out and "task-loop stop" in out and "task-loop start" in out, "the running task loop and its restart commands are named")
		version["v"] = "11.1.0"
		out = install(target)
		ok("restarts itself" in out and "keeps the old code" not in out.split("task loop")[0], "a dashboard of 11.1.0: restarts itself, no restart needed")
		ok(dash.poll() is None and loop.poll() is None, "no process was stopped")
		# state folder outside the kit folder (config state_dir)
		moved = T / "elsewhere"
		(moved / "plugins" / "task_progress").mkdir(parents=True)
		for f in list((kit / ".state").glob("dashboard-*.pid")):
			shutil.move(str(f), str(moved / f.name))
		shutil.move(str(kit / ".state" / "plugins" / "task_progress" / "task-loop.pid.json"), str(moved / "plugins" / "task_progress" / "task-loop.pid.json"))
		(kit / "session-master-config.json").write_text(json.dumps({"state_dir": str(moved)}))
		out = install(target)
		ok("dashboard (pid %d" % dash.pid in out and "task loop (pid %d)" % loop.pid in out, "processes of a configured state_dir are found")
		ok(not (T / "never").exists(), "nothing is created")
		(kit / "session-master-config.json").write_text(json.dumps({"state_dir": str(T / "never")}))
		install(target)
		ok(not (T / "never").exists(), "--dry-run does not create the state folder")
	finally:
		srv.shutdown()
		for p in (dash, loop):
			p.kill()
			p.wait()


try:
	check_who()
	check_install()
finally:
	shutil.rmtree(str(T), ignore_errors=True)
print("upgrade-hints: %s" % ("PASS" if not fails else "FAIL %d" % fails))
sys.exit(1 if fails else 0)
