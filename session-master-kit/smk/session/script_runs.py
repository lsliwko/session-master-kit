"""Runs of the script buttons of questions.

A button stores a label, the path of a script, an argument list and the SHA-256 of the script. `start` spawns a detached supervisor
(`run`) that checks the file again, runs exactly the checked bytes without a shell command line in their own process group, keeps a
size-limited log and reports the end once: one inbox post and one chat line. One run at a time per state folder. All records are in
`question-scripts/` of the state folder; a run survives a restart of the dashboard server, and `reconcile` reports a run whose supervisor
is gone."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time

from smk.ledger import access
from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.base.errors import KitError
from smk.base.flat import submod
from smk.project import agent_env
from smk.project.registry import canonical, inside
from smk.session import home
from smk.session import inbox
from smk.session import locking

SENDER = "script-button"	# the sender of the post at the end of a run: urgent, never held back
MAX_ACTIONS, MAX_LABEL, MAX_ARGS, MAX_ARG = 6, 80, 32, 1000
MAX_SCRIPT = 100_000	# bytes; a shell script is passed as one argument
MAX_LOG = 2_000_000	# bytes; a longer log keeps its second half
TAIL_LINES, TAIL_LINE, KEPT_RUNS = 15, 300, 40
ACTIVE = ("starting", "running")
GRACE = 3.0
# not for the script: what lets a process write as the master or as an agent run
_IDENTITY = ("SESSION_MASTER_FENCE_TOKEN", "SESSION_MASTER_SESSION_ID", "SESSION_MASTER_DASHBOARD_WRITE", "SMK_AGENT_RUN_TOKEN", "SMK_REQUEST_ID")
# The script starts only after its process is recorded: a supervisor killed before that leaves an empty input and nothing runs.
_PYTHON = ("import os, sys, types\n"
           "size = int(sys.stdin.buffer.readline() or -1)\n"
           "code = sys.stdin.buffer.read(max(size, 0))\n"
           "if len(code) != size:\n"
           "\tsys.exit(125)\n"
           "os.dup2(os.open(os.devnull, os.O_RDONLY), 0)\n"
           "path = sys.argv[1]\n"
           "sys.argv = sys.argv[1:]\n"
           "if not getattr(sys.flags, 'safe_path', False):\n"	# -P, -I: the script's folder is not searched
           "\tsys.path[0] = os.path.dirname(path)\n"
           "bootstrap, main = sys.modules['__main__'], types.ModuleType('__main__')\n"	# a real module: pickle finds its classes
           "main.__dict__.update({'__%s__' % 'file': path, '__builtins__': __builtins__})\n"	# the script's own path
           "sys.modules['__main__'] = main\n"
           "exec(compile(code, path, 'exec'), main.__dict__)\n")
_GATE = 'read -r _smk_go || exit 125; exec "$0" "$@" </dev/null'
_SHELL_WORD = re.compile(r"[-+][abefhklmnprtuvxBCEHPT]+")
_SHELL_PAIR = re.compile(r"[-+][abefhklmnprtuvxBCEHPT]*o")	# followed by the name of a `set -o` option
_PYTHON_WORD = re.compile(r"-[BEIOPRSbdqsuv]+|-[WX]\S+")
_BOOT = ("import sys\n"
         "sys.path.insert(0, sys.argv[1])\n"
         "import master\n"
         "from smk.session import script_runs\n"
         "script_runs.run(sys.argv[2])\n")


class Busy(KitError):
	"""Another run is active."""


def _folder():
	return os.path.join(home.STATE, "question-scripts")


def _run_folder(run_id):
	return os.path.join(_folder(), run_id)


def project_folder(key):
	"""The folder of project KEY; scripts of its questions start there."""
	if home.PROJECTS and key in home.PROJECTS.rows:
		return home.PROJECTS.folder(key)
	if key == "home":
		return home.PROJECT
	raise KitError("The project of this question is not registered")


@contextlib.contextmanager
def _locked(name="lock"):
	os.makedirs(_folder(), exist_ok=True)
	with open(os.path.join(_folder(), name), "a+") as f:
		locking.lock_ex(f)
		yield


def _load():
	try:
		with open(os.path.join(_folder(), "runs.json"), encoding="utf-8") as f:
			from smk.base import local_rows, versions
			return {k: local_rows.check(row, "runs.json") for k, row in versions.loads(f.read()).items()}
	except FileNotFoundError:
		return {}
	except (OSError, ValueError) as ex:
		raise KitError(f"Cannot read the script runs: {ex}") from ex


def _save(runs):
	for run_id in sorted((k for k, r in runs.items() if r["status"] not in ACTIVE and r.get("posted") and r.get("chatted")),
	                     key=lambda k: runs[k]["started"])[:-KEPT_RUNS]:
		del runs[run_id]
		shutil.rmtree(_run_folder(run_id), ignore_errors=True)
	PC.state_files().write_file(os.path.join(_folder(), "runs.json"), json.dumps(runs))


def _read_script(path, key):
	"""The bytes of the plain file PATH (links followed) inside the folder of project KEY or the state folder."""
	real = os.path.realpath(path)
	if not any(inside(canonical(real), canonical(root)) for root in (project_folder(key), home.STATE)):
		raise KitError(f"Refused: {path} lies outside the project of the question and the state folder")
	try:
		if not stat.S_ISREG(os.stat(real).st_mode):
			raise KitError(f"Refused: {path} is not a plain file")
		fd = os.open(real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
		with os.fdopen(fd, "rb") as f:
			if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
				raise KitError(f"Refused: {path} is not a plain file")
			data = f.read(MAX_SCRIPT + 1)
	except OSError as ex:
		raise KitError(f"Refused: cannot read {path}: {ex.strerror}") from ex
	if len(data) > MAX_SCRIPT:
		raise KitError(f"Refused: {path} is larger than {MAX_SCRIPT} bytes")
	return data


def _options(kind, words):
	"""The shebang's option words, passed on as they are; None when one cannot be carried over exactly."""
	i = 0
	while i < len(words):
		if kind == "python":
			if not _PYTHON_WORD.fullmatch(words[i]):
				return None
		elif _SHELL_PAIR.fullmatch(words[i]) and i + 1 < len(words) and re.fullmatch(r"[a-z]+", words[i + 1]):
			i += 1
		elif not _SHELL_WORD.fullmatch(words[i]):
			return None
		i += 1
	return words


def _named(kind, words):
	"""The program to start for the interpreter that the first line's WORDS name: '' for the one a button finds itself (the server's
	Python, `bash` or `sh` of the PATH), else the named file; None when the button would run another one than the line names."""
	if os.path.basename(words[0]) == "env":
		rest = words[1:][words[1:2] == ["-S"]:]
		return "" if words[0] in ("/usr/bin/env", "/bin/env") and rest[0] in ("python3", "bash", "sh") else None
	named = words[0]
	same = os.path.normcase(named) == os.path.normcase((sys.executable if kind == "python" else shutil.which(kind)) or "")
	if not same and named not in (("/usr/bin/python3",) if kind == "python" else ("/bin/bash", "/bin/sh")):
		return None
	if PC.is_windows():	# the /bin and /usr/bin names are no files here
		return ""
	return named if os.path.isfile(named) else None


def _interpreter(path, data):
	"""('python', 'bash' or 'sh', the option words, the program `_named` gives) by the first line, else by the ending."""
	first = data.split(b"\n", 1)[0].decode("utf-8", "replace") if data.startswith(b"#!") else ""
	words, options, program = first[2:].split(), [], ""
	if words:
		rest = words[1:]
		if os.path.basename(words[0]) == "env":
			rest = rest[1:] if rest[:1] == ["-S"] else rest
			name, rest = os.path.basename(rest[0]) if rest else "", rest[1:]
		else:
			name = os.path.basename(words[0])
		kind = "python" if name.startswith("python") else name if name in ("bash", "sh") else None
		if kind or name.startswith("-") or "=" in name:	# the last two: options or settings of `env`
			options = _options(kind, rest) if kind else None
			if options is None:
				raise KitError(f"Refused: the first line of {path} has options a button cannot pass on exactly ({first}). "
				               "Set them inside the script.")
			program = _named(kind, words)
			if program is None:
				raise KitError(f"Refused: the first line of {path} names another interpreter than the one a button runs ({first}). "
				               "Use /usr/bin/env python3, bash or sh.")
	else:
		kind = {".py": "python", ".sh": "sh"}.get(os.path.splitext(path)[1].lower())
	if not kind:
		raise KitError(f"Refused: {path} is neither a bash, sh nor Python script")
	if b"\0" in data:
		raise KitError(f"Refused: {path} is not a text file")
	return kind, options, program


def _limits(label, args):
	"""The limits of a button, checked when it is stored and again when it is started."""
	if not isinstance(label, str) or not label or len(label) > MAX_LABEL or not label.isprintable():
		raise KitError(f"A button label needs 1 to {MAX_LABEL} printable characters")
	if not isinstance(args, list) or len(args) > MAX_ARGS or any(not isinstance(a, str) or len(a) > MAX_ARG or "\0" in a for a in args):
		raise KitError(f"At most {MAX_ARGS} arguments of {MAX_ARG} characters each")


def refuse_not_executable(path):
	"""A button's script carries the execute bit; Windows has none."""
	if not PC.is_windows() and not os.access(path, os.X_OK):
		raise KitError(f"Refused: {path} is not executable (chmod +x, then attach it again)")


def validate(specs, key):
	"""The stored form of the buttons SPECS = [[LABEL, SCRIPT, ARG, ...]] of a question of project KEY; a relative script is looked up
	in the project's folder."""
	if len(specs) > MAX_ACTIONS:
		raise KitError(f"At most {MAX_ACTIONS} script buttons per question")
	out = []
	for label, script, *args in specs:
		label = label.strip()
		_limits(label, args)
		root = os.path.realpath(project_folder(key))
		path = os.path.realpath(os.path.join(root, os.path.expanduser(script)))
		data = _read_script(path, key)
		_interpreter(path, data)
		refuse_not_executable(path)
		if inside(canonical(path), canonical(root)):	# state-folder buttons remain local
			path = os.path.relpath(path, root).replace(os.sep, "/")
		action = {"label": label, "path": path, "args": args, "sha256": hashlib.sha256(data).hexdigest()}
		action["id"] = hashlib.sha256(json.dumps(action, sort_keys=True).encode()).hexdigest()[:12]
		if any(a["id"] == action["id"] for a in out):
			raise KitError(f"The button {label!r} is named twice")
		out.append(action)
	return out


def check(action, key):
	"""The checked bytes of the script of ACTION; refused when it moved out of the folders or changed since it was attached."""
	_limits(action.get("label"), action.get("args"))
	data = _read_script(os.path.join(project_folder(key), action["path"]), key)
	if hashlib.sha256(data).hexdigest() != action["sha256"]:
		raise KitError(f"Refused: {os.path.basename(action['path'])} changed since the button was attached. The master attaches it again.")
	return data


def _identity(pid):
	row = PC.fresh_process_row(pid)
	return {"pid": pid, "start": (row or {}).get("start") or ""}


def _alive(who):
	"""False only when the recorded process is surely gone (or its pid now belongs to another one)."""
	if not who:
		return False
	start = PC.lock_process_start(who["pid"])
	if start == "" or PC.pid_zombie(who["pid"]) is True:
		return False
	return start is None or not who["start"] or start == who["start"]


def _owned(who, pid):
	"""True only when PID surely is the recorded process: the condition of every signal."""
	return bool(who and who["start"]) and pid == who["pid"] and PC.fresh_process_row(pid) is not None and _identity(pid)["start"] == who["start"]


def _tail(log):
	try:
		with open(log, "rb") as f:
			f.seek(max(0, os.fstat(f.fileno()).st_size - 8000))
			lines = f.read().decode("utf-8", "replace").splitlines()
	except OSError:
		return []
	return [PC.terminal_text(line)[:TAIL_LINE] for line in lines if line.strip()][-TAIL_LINES:]


def _finish(run_id, rec, code, note=""):
	rec.update(status="done" if code == 0 and not note else "failed", exit=code, note=note, ended=time.time(),
	           tail=_tail(os.path.join(_run_folder(run_id), "output.log")))


def _reconcile(runs):
	"""Finish the runs whose supervisor and script are both gone; True when a record changed."""
	changed = False
	for run_id, rec in runs.items():
		if rec["status"] not in ACTIVE or _alive(rec.get("runner")) or (not rec.get("runner") and time.time() - rec["started"] < 30):
			continue
		if _alive(rec.get("child")):
			continue
		stopped = os.path.exists(os.path.join(_run_folder(run_id), "stop"))
		_finish(run_id, rec, None, "stopped" if stopped else "found dead: its supervisor ended without a result")
		changed = True
	return changed


def reconcile():
	"""Finish dead runs and send the reports still missing."""
	if not os.path.isdir(_folder()):
		return
	with _locked():
		runs = _load()
		if _reconcile(runs):
			_save(runs)
	failed = None
	for run_id, rec in runs.items():
		try:
			waits = rec.get("chatted") or time.time() < _next_chat(rec)	# the chat line is sent or its next try comes later
			if rec["status"] not in ACTIVE and not (rec.get("posted") and waits) and not _alive(rec.get("runner")):
				report(run_id)
		except Exception as ex:	# the reports of the other runs still go out
			failed = failed or ex
	if failed:
		raise failed


def _next_chat(rec):
	"""The time before which the chat line of the run REC is not tried again; 0 without a usable one."""
	stamp = rec.get("chat_after")
	return stamp if type(stamp) in (int, float) else 0


def watch(stop, every=5.0):
	"""The server's look at the runs, until the event STOP is set."""
	said = ""
	while True:
		try:
			reconcile()
		except Exception as ex:	# the next round tries again; the server goes on
			if str(ex) != said:
				said = str(ex)
				print(f"script runs: {said}", file=sys.stderr, flush=True)
		if stop.wait(every):
			return


def _describe(rec):
	seconds = int(rec["ended"] - rec["started"])
	took = f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"
	code = "unknown" if rec.get("exit") is None else rec["exit"]
	return f"{rec['status']}{' (' + rec['note'] + ')' if rec.get('note') else ''}, exit {code}, after {took}"


def _plain(text):
	"""TEXT as a Markdown code span, so that the chat shows it as it is."""
	fence = "`" * (1 + max((len(run) for run in re.findall("`+", text)), default=0))
	pad = " " if text.startswith("`") or text.endswith("`") else ""
	return f"{fence}{pad}{text}{pad}{fence}"


def report(run_id):
	"""Send the one inbox post and the one chat line of a finished run; what failed is tried again by `reconcile`."""
	with _locked("report-lock"):
		with _locked():
			rec = _load().get(run_id)
		if not rec or rec["status"] in ACTIVE:
			return
		log = os.path.join(_run_folder(run_id), "output.log")
		done = {}
		if not rec.get("posted"):
			text = (f"Q{rec['q']} script '{rec['label']}' ended: {_describe(rec)}. Log: {log}"
			        + ("\nLast output:\n" + "\n".join(rec.get("tail") or ()) if rec.get("tail") else "\nNo output."))
			inbox.post(SENDER, text, quiet=True, project_id=rec["project"], answer_id="script-run:" + run_id)
			done["posted"] = True
		if not rec.get("chatted") and time.time() >= _next_chat(rec):
			try:
				access.current(submod)
				from smk.ledger import script_actions
				script_actions.chat_line(rec["q"], run_id, rec, f"Script {_plain(rec['label'])}: {_describe(rec)}. Log: {log}")
				done["chatted"] = True
			except (KitError, OSError, PC.state_files().LockTimeout) as ex:
				print(f"script run {run_id}: no chat line yet: {ex}", file=sys.stderr, flush=True)
				done["chat_tries"] = rec.get("chat_tries", 0) + 1
				done["chat_after"] = time.time() + min(3600, 2 ** min(done["chat_tries"], 12))	# failed is not sent: later again
		with _locked():
			runs = _load()
			if run_id in runs:
				runs[run_id].update(done)
				_save(runs)


def _when(stamp):
	return timefmt.format_local(stamp, offset=True) if stamp else None


def _incomplete():
	"""Check the current ledger, including restore markers absent from question events."""
	access.current(submod)
	from smk.ledger import places, revisions
	return "gap" in revisions.load(places.ledger_path()).values


def view(events, n):
	"""What the question dialog shows: (buttons with their state, True while they may be started)."""
	access.current(submod)
	from smk.ledger import script_actions
	actions = script_actions.of(events, n)
	if not actions and not os.path.isdir(_folder()):
		return [], False
	with _locked():
		runs = _load()
	latest = {}
	for rec in sorted(runs.values(), key=lambda r: r["started"]):
		if rec["q"] == n:
			latest[rec["action"]] = rec
	out = []
	known = {a["id"] for a in actions}
	gone = [{"id": r["action"], "label": r["label"], "path": (r.get("spec") or {}).get("path", "")}	# a run whose button is gone keeps Stop
	        for r in latest.values() if r["status"] in ACTIVE and r["action"] not in known]
	for action in actions + gone:
		rec = latest.get(action["id"])
		status = "ready" if not rec else "running" if rec["status"] in ACTIVE else rec["status"]
		out.append({"id": action["id"], "label": action["label"], "script": os.path.basename(action["path"]), "status": status,
		            "since": _when(rec and rec["started"]), "ended": _when(rec and rec.get("ended")),
		            "exit": rec.get("exit") if rec else None, "note": (rec or {}).get("note", "")})
	return out, script_actions.state(events, n)[1] and not _incomplete()


def refuse_running(n):
	"""Refuse to change the buttons of question N while one of them runs."""
	if not os.path.isdir(_folder()):
		return
	with _locked():
		runs = _load()
		if _reconcile(runs):
			_save(runs)
	busy = next((r for r in runs.values() if r["q"] == n and r["status"] in ACTIVE), None)
	if busy:
		raise KitError(f"Refused: the script of the button '{busy['label']}' of Q{n} runs. Stop it or wait for its end.")


def _find(events, n, action_id):
	access.current(submod)
	from smk.ledger import script_actions
	action = next((a for a in script_actions.of(events, n) if a["id"] == action_id), None)
	if not action:
		raise KitError("Unknown script button (the question changed; open it again)")
	key, active = script_actions.state(events, n)
	return action, key, active


def start(events, n, action_id):
	"""Start the button ACTION_ID of question N; returns the run id."""
	from smk.base import suspension
	if suspension.active():
		raise KitError(suspension.ERROR)
	if _incomplete():
		raise KitError("Incomplete ledger history. Restore missing revisions before running scripts.")
	action, key, active = _find(events, n, action_id)
	from smk.ledger import script_actions
	if len(script_actions.of(events, n)) > MAX_ACTIONS:
		raise KitError(f"At most {MAX_ACTIONS} script buttons per question")
	if not active:
		raise KitError(f"Q{n} is answered or closed: its buttons are not active")
	with _locked():
		runs = _load()
		if _reconcile(runs):
			_save(runs)
		busy = next((r for r in runs.values() if r["status"] in ACTIVE), None)
		if busy:
			raise Busy(f"Already running: Q{busy['q']} '{busy['label']}' since {timefmt.format_local(busy['started'], fmt='%H:%M')}. "
			           "Stop it or wait for its end.")
		check(action, key)
		run_id = os.urandom(12).hex()
		rec = runs[run_id] = {"schema": 1, "q": n, "action": action["id"], "label": action["label"], "project": key, "spec": action,
		                      "status": "starting", "started": time.time()}
		os.makedirs(_run_folder(run_id), exist_ok=True)
		_save(runs)
		env = dict(os.environ, SESSION_MASTER_DIR=home.STATE, SESSION_MASTER_PROJECT_DIR=home.PROJECT, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1")
		try:
			pid = PC.spawn_detached([sys.executable, "-I", "-c", _BOOT, home.KIT_DIR, run_id], os.path.join(_run_folder(run_id), "runner.log"), env=env)
		except (OSError, ValueError, IndexError, subprocess.SubprocessError) as ex:
			del runs[run_id]
			_save(runs)
			raise KitError(f"Could not start: {ex}") from ex
		rec["runner"] = _identity(pid)
		_save(runs)
	return run_id


def stop(n, action_id):
	"""Stop the running button ACTION_ID of question N: only the process group this button started."""
	with _locked():
		runs = _load()
		found = next(((i, r) for i, r in runs.items() if r["q"] == n and r["action"] == action_id and r["status"] in ACTIVE), None)
		if not found:
			raise KitError("This script does not run")
		run_id, rec = found
		PC.state_files().write_file(os.path.join(_run_folder(run_id), "stop"), "stop\n")
		if _alive(rec.get("runner")):
			return	# the supervisor ends its own, unreaped child
		child = rec.get("child")
		if _alive(child):
			if not PC.stop_process_wait(child["pid"], GRACE, still_owned=lambda pid: _owned(child, pid), group=True):
				raise KitError("The process cannot be verified or does not end; nothing else was signalled")
			PC.end_leftover_group(child["pid"], GRACE)	# members that outlive their leader
		_finish(run_id, rec, None, "stopped")
		_save(runs)
	report(run_id)


def _trim(path):
	"""Keep the second half of a log over the limit. The script appends to the file itself, so it can go on without its supervisor."""
	with contextlib.suppress(OSError):
		if os.path.getsize(path) <= MAX_LOG:
			return
		with open(path, "r+b", buffering=0) as log:
			got, end = log.seek(-(MAX_LOG // 2), os.SEEK_END), 0
			data = b"[earlier output cut]\n"
			while data:	# until nothing came since the last look: what the script writes meanwhile is kept too
				log.seek(end)
				while data:
					written = log.write(data)
					data, end = data[written:], end + written
				log.seek(got)
				data = log.read()
				got += len(data)
			log.truncate(end)


def _normal_priority():
	"""Leave a background state this process has inherited, so that what it starts runs at normal priority. A raised niceness cannot be
	lowered without root: the returned note says so, as it does when the background state may still hold ('' when there is nothing to say)."""
	if PC.is_windows():
		return ""
	if not PC.leave_background():
		return "[this script may run in the background, as the dashboard does: start the dashboard at normal priority]"
	nice = os.getpriority(os.PRIO_PROCESS, 0)
	if nice <= 0:
		return ""
	return f"[this script runs at nice {nice}, as the dashboard does: start the dashboard at normal priority]"


def _spawn(rec, log):
	"""Check the script again and start exactly the checked bytes, its output in the file LOG: (process, what releases it)."""
	spec, key = rec["spec"], rec["project"]
	data = check(spec, key)
	kind, options, program = _interpreter(spec["path"], data)
	env, _ = agent_env.clean(dict(os.environ), agent_env.allowed(home.CONFIG, home.PROJECTS, key))
	for name in _IDENTITY + ("MASTER_NO_CAFFEINE", "MASTER_NO_STATS"):
		env.pop(name, None)
	if kind == "python":
		argv = [program or sys.executable, "-u", *options, "-c", _PYTHON, spec["path"], *spec["args"]]
		feed = b"%d\n" % len(data) + data
	else:
		shell = program or shutil.which(kind)
		if not shell:
			raise KitError(f"Refused: no {kind} on this machine")
		script = data.decode("utf-8", "surrogateescape")
		argv = [shell, "-c", _GATE, shell, *options, "-c", script, spec["path"], *spec["args"]]
		feed = b"go\n"
	note = _normal_priority()
	if note:
		print(note, file=sys.stderr, flush=True)	# runner.log: the output of the script stays its own
	with open(log, "ab") as out:
		out.truncate(0)
		proc = subprocess.Popen(argv, cwd=project_folder(key), env=env, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
		                        **PC.group_kwargs())
	return proc, feed


def run(run_id):
	"""The supervisor of one run (its own detached process)."""
	from smk.base import suspension
	stop_file = os.path.join(_run_folder(run_id), "stop")
	log = os.path.join(_run_folder(run_id), "output.log")
	proc = None
	with _locked():
		runs = _load()
		rec = runs.get(run_id)
		if not rec or rec["status"] != "starting":
			return
		rec["runner"] = _identity(os.getpid())
		if suspension.active() or os.path.exists(stop_file):
			_finish(run_id, rec, None, "stopped")
		else:
			try:
				if _incomplete():
					raise KitError("Incomplete ledger history. Restore missing revisions before running scripts.")
				proc, feed = _spawn(rec, log)
			except (KitError, OSError, ValueError) as ex:
				_finish(run_id, rec, None, str(ex))
			else:
				rec.update(status="running", child=_identity(proc.pid))
		_save(runs)
	if proc:
		with contextlib.suppress(OSError):	# recorded now: let the script run
			if not suspension.active():
				proc.stdin.write(feed)
			proc.stdin.close()
		stopped = False
		while proc.poll() is None:	# not reaped yet: the pid and its group are still this child's
			# Stop ends the group (kill_tree); at a normal end what the script left in its group stays, on purpose
			if suspension.active() or os.path.exists(stop_file):
				PC.kill_tree(proc, grace=GRACE)
				stopped = True
				proc.wait()
			else:
				_trim(log)
				time.sleep(0.2)
		_trim(log)
		with _locked():
			runs = _load()
			_finish(run_id, runs[run_id], proc.returncode, "stopped" if stopped else "")
			_save(runs)
	report(run_id)
