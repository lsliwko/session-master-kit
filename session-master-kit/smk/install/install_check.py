#!/usr/bin/env python3
"""Self-test of a freshly installed kit: installer.py runs it after the files were copied and puts the previous version back when it fails.

run() copies the installed kit files into a temporary project and checks them there: every module loads, the commands of COMMANDS exit
with 0, and every hook command of the templates accepts a harmless event. The checks get an environment built from scratch (own home,
state and temp folder, dead proxy), so the project, its ledger, lock and state, and the user's settings are not touched.
`install_check.py KIT_DIR` is the child process that loads the modules; it prints one JSON list of [file, error].
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

M = globals().get("M")	# the master module (set by master._submod)
LIMIT = 120	# seconds for the whole self-test
WORKERS = 4	# checks that run at the same time
COMMANDS = (["version"], ["status"], ["t-list"], ["platform-check"])	# master.py commands that must exit with 0
# variables a child process needs from the system; every other one (project, state, session, host settings) stays out
_KEEP_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
             "PSMODULEPATH", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "USERNAME", "USER", "LOGNAME", "LANG", "LC_ALL",
             "LC_CTYPE", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH")
_HOOK_COMMAND = re.compile(r"session-master-kit/hook\.(?:sh|cmd)(?:\\\")?\s+([\w-]+)")	# the launcher and the hook NAME
_BLOCKED = re.compile(r":\s*\"(?:deny|block)\"")	# the decision field of any host


def _error(ex):
	"""One-line text of the exception EX."""
	return " ".join(("%s: %s" % (type(ex).__name__, ex)).split())[:300]


def load_modules(kit):
	"""Load every Python file of the folder KIT in this process -> [(file, error)] of those that cannot be loaded.

	master.py gets its facade after it ran (as its loaders do); a script without a `__main__` guard may end with SystemExit."""
	import importlib.util
	sys.dont_write_bytecode = True
	names = sorted(f for f in os.listdir(kit) if f.endswith(".py"))
	prov = os.path.join(kit, "providers")
	names += ["providers/" + f for f in sorted(os.listdir(prov), key=lambda f: (f != "base.py", f)) if f.endswith(".py")] if os.path.isdir(prov) else []
	bad, sources = [], {}
	for name in names:
		try:
			with open(os.path.join(kit, name), "rb") as f:
				sources[name] = f.read()
			compile(sources[name], name, "exec")
		except (OSError, SyntaxError, ValueError) as ex:
			bad.append((name, _error(ex)))
	if bad:
		return bad	# a file that does not compile also breaks the files that load it: name only the cause
	master = None
	for name in sorted(names, key=lambda n: n != "master.py"):
		mod_name = "smk_check_" + re.sub(r"\W", "_", name[:-3])
		try:
			spec = importlib.util.spec_from_file_location(mod_name, os.path.join(kit, name))
			mod = importlib.util.module_from_spec(spec)
			sys.modules[mod_name] = mod
			if master is not None and not name.startswith("providers/"):
				mod.M = master
			if name.startswith("providers/") and name not in ("providers/base.py", "providers/__init__.py"):
				from smk.providers.compat import legacy_base
				legacy_base(mod, sys.modules["smk_check_providers_base"])
			spec.loader.exec_module(mod)
			if name == "master.py":
				master = mod
				if hasattr(mod, "attach_facade"):
					mod.attach_facade(mod)
		except SystemExit:
			pass
		except Exception as ex:
			bad.append((name, _error(ex)))
			if name == "master.py":
				break	# the other modules need it
	return bad


def package_files(kit):
	"""Relative paths (with "/") of every Python file of the package folder smk in the folder KIT, sorted."""
	found = []
	for root, dirs, files in os.walk(os.path.join(kit, "smk")):
		dirs[:] = sorted(d for d in dirs if d != "__pycache__")
		found.extend(os.path.relpath(os.path.join(root, f), kit).replace(os.sep, "/") for f in sorted(files) if f.endswith(".py"))
	return found


def load_package(kit):
	"""Import every module of the package smk of the folder KIT -> [(file, error)] of those that fail. A process holds one package, so this
	runs in a process of its own (the `install_check.py KIT` child), after the files were compiled by load_modules."""
	import importlib.util
	sys.dont_write_bytecode = True
	bad = []
	files = package_files(kit)
	if not files:
		return bad
	loader = os.path.join(kit, "kit_loader.py")
	try:
		spec = importlib.util.spec_from_file_location("smk_kit_loader", loader)
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		sys.modules["smk_kit_loader"] = mod
		mod.install()
	except Exception as ex:
		return [("kit_loader.py", _error(ex))]
	for rel in files:
		parts = rel[:-3].split("/")
		try:
			importlib.import_module(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
		except SystemExit:
			pass
		except Exception as ex:
			bad.append((rel, _error(ex)))
	return bad


def report_lines(record, kit=True):
	"""Lines for claim and the installer: projects without docs/, tools/ or rules, and with KIT the kit files that differ from the install."""
	from smk.install import scaffold
	out = scaffold.missing_lines(record)
	differ = differ_line(record.kit_dir, record.kit_rel) if kit else ""
	return out + ([differ] if differ else [])


def differ_line(dest, kit_rel):
	"""kit_files.line for the layers above smk.install: the session start names changed kit files."""
	from smk.install import kit_files
	return kit_files.line(dest, kit_rel)


def differences(dest):
	"""kit_files.check for `master.py kit-check`."""
	from smk.install import kit_files
	return kit_files.check(dest)


def record_mismatch(dest):
	"""kit_files.mismatch for `master.py kit-check`."""
	from smk.install import kit_files
	return kit_files.mismatch(dest)


def restore_files(dest, names, everything, dry):
	"""kit_files.restore for `master.py kit-restore`."""
	from smk.install import kit_files
	return kit_files.restore(dest, names, everything=everything, dry=dry)


def make_starter_files(record, key, dry):
	"""scaffold.run for `master.py scaffold`."""
	from smk.install import scaffold
	return scaffold.run(record, key, dry=dry)


def hook_commands(kit, rels):
	"""[(script, [arguments])] of every hook NAME started in the hook templates among the files RELS of the folder KIT, each once. A name
	that hook_calls.HOOKS does not know stays its own script, so its check fails."""
	from smk.session.hook_calls import HOOKS
	out = []
	for rel in rels:
		if re.match(r"templates[\\/]hooks\..*\.json$", rel):
			with open(os.path.join(kit, rel), encoding="utf-8") as f:
				for name in _HOOK_COMMAND.findall(f.read()):
					script, args = HOOKS.get(name, (name, ()))
					if (script, list(args)) not in out:
						out.append((script, list(args)))
	return out


def hook_event(script, args, project):
	"""A harmless event (dict) for the hook SCRIPT with ARGS in the folder PROJECT."""
	tool, tool_input = "Bash", {"command": "echo self-test"}
	if script == "agent-brief-hook.py" or "agent-hook" in args:
		tool, tool_input = "Agent", {"description": "self-test", "prompt": "Read docs/hard-rules.md first.\nSTOP AFTER: Reply with OK."}
	elif script == "codex-patch-hook.py":
		tool, tool_input = "apply_patch", {"command": "*** Begin Patch\n*** Add File: self-test.txt\n+OK\n*** End Patch"}
	return {"session_id": "self-test", "cwd": project, "prompt": "self-test", "tool_name": tool, "tool_input": tool_input,
	        "tool_response": {}, "source": "compact", "stop_hook_active": False}


def _environment(tmp, project):
	"""Environment of the checks: system variables only, with home, state and temp folder inside TMP and no way to the network."""
	env = {k: v for k, v in os.environ.items() if k.upper() in _KEEP_ENV}
	env["PATH"] = os.pathsep.join(p for p in (env.get("PATH"), os.defpath) if p)	# the process table needs a system program
	home, temp = os.path.join(tmp, "home"), os.path.join(tmp, "temp")
	os.makedirs(home)
	os.makedirs(temp)
	for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
		env[name] = home
	for name in ("TMPDIR", "TEMP", "TMP"):
		env[name] = temp
	for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
		env[name] = "http://127.0.0.1:9"
	env.update(PYTHONIOENCODING="utf-8", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1", SMK_QUOTA_CACHE_ONLY="1",
	           SESSION_MASTER_HELPER_LLM="0", SESSION_MASTER_SERVER="off")
	return M.P.child_env(project, os.path.join(tmp, "state"), os.getpid(), base=env)


def _judge_hook(script, out):
	"""Reason why the standard output OUT of the hook SCRIPT is wrong, or ""."""
	if script == "statusline.py" or not out.strip():
		return ""	# a status line is plain text; no output means "go on"
	if _BLOCKED.search(out):
		return "a harmless event was blocked: " + out.strip()[:200]
	try:
		json.loads(out)
	except ValueError:
		if out.lstrip()[:1] in ("{", "["):
			return "invalid JSON output: " + out.strip()[:200]
	return ""


def run(kit, rels, limit=None):
	"""Check the kit files RELS of the installed folder KIT in a temporary project -> [(check, reason)], empty when everything works.

	LIMIT: seconds for all checks together (default LIMIT); a check that does not end in time counts as failed."""
	from concurrent.futures import ThreadPoolExecutor
	end = time.time() + (limit or LIMIT)
	tmp = M.P.temp_folder(os.path.dirname(os.path.abspath(kit)), "install")
	try:
		project = os.path.join(tmp, "project")
		copy = os.path.join(project, M.KIT_FOLDER)
		for rel in rels:
			os.makedirs(os.path.dirname(os.path.join(copy, rel)), exist_ok=True)
			shutil.copyfile(os.path.join(kit, rel), os.path.join(copy, rel))
		env = _environment(tmp, project)

		def execute(name, argv, stdin=""):
			"""Run `python -I ARGV` in the temporary project -> (standard output, reason of a failure or "")."""
			left = end - time.time()
			if left <= 0:
				return "", "not started within the time limit"
			proc = subprocess.Popen([sys.executable, "-I"] + argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
			                        cwd=project, env=env, **dict(M.PC.text_kwargs(), **M.PC.group_kwargs()))
			try:
				out, err = proc.communicate(stdin, timeout=left)
			except subprocess.TimeoutExpired:
				M.PC.kill_tree(proc)
				proc.communicate()
				return "", "no answer within the time limit"
			if proc.returncode or "Traceback (most recent call last)" in err:
				lines = [x for x in (err.strip() or out.strip()).splitlines() if x.strip()]
				return out, "exit code %d: %s" % (proc.returncode, lines[-1].strip()[:300] if lines else "no output")
			return out, ""

		def modules():
			"""Check that every module loads."""
			out, reason = execute("modules", [os.path.abspath(__file__), copy])
			if reason:
				return [("modules", reason)]
			return [("module " + name, error) for name, error in json.loads(out.splitlines()[-1])]

		def command(args):
			"""Check one master.py command."""
			out, reason = execute(args[0], [os.path.join(copy, "master.py")] + args)
			fails = [x for x in out.splitlines() if x.startswith("FAIL")]
			return [("command " + args[0], "; ".join(fails) or reason)] if reason else []

		def hook(script, args):
			"""Check one hook command."""
			out, reason = execute(script, [os.path.join(copy, script)] + args, json.dumps(hook_event(script, args, project)))
			reason = reason or _judge_hook(script, out)
			return [("hook " + " ".join([script] + args), reason)] if reason else []

		failed = modules()
		if failed:
			return failed	# everything below loads the same files: name only the cause
		with ThreadPoolExecutor(WORKERS) as pool:
			jobs = [pool.submit(command, list(args)) for args in COMMANDS]
			jobs += [pool.submit(hook, script, args) for script, args in hook_commands(copy, rels)]
			return [f for job in jobs for f in job.result()]
	finally:
		shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
	import io
	_out, sys.stdout = sys.stdout, io.StringIO()	# what a module prints while it loads is not part of the answer
	_kit = os.path.abspath(sys.argv[1])
	_bad = load_modules(_kit)
	if not _bad:
		_bad = load_package(_kit)
	sys.stdout = _out
	print(json.dumps(_bad))


def hook_modules():
	"""(installer, master_hooks) for the hook warning of the dashboard."""
	from smk.install import installer, master_hooks
	return installer, master_hooks
