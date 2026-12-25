"""Argument checks of the built-in commands (usage errors before the handler runs) and the small helpers their handlers share."""
import re
import sys

from smk.cli import options
from smk.session import master_lock
from smk.session import processes


def _has_int(v):
	"""True when V parses as an integer."""
	try:
		int(v)
		return True
	except (TypeError, ValueError):
		return False


def _has_num(v):
	"""True when V parses as a number (int or float)."""
	try:
		float(v)
		return True
	except (TypeError, ValueError):
		return False


def item_number(v):
	"""Number of a question/task reference written `12`, `Q12` or `T12` (None when it is no such reference)."""
	t = str(v).lstrip("QqTt")
	return int(t) if t.isdigit() else None


def _opt_value_missing(a, name, check):
	"""True when option NAME is present in A without a value accepted by CHECK."""
	return name in a and (a.index(name) + 1 >= len(a) or not check(a[a.index(name) + 1]))


def _default_sender():
	"""T80: name of the live, verified master when THIS process is it (else None: `post` keeps requiring --from)."""
	try:
		lock = master_lock.read_lock()
		if lock and lock.get("name") and processes.owner_state(lock) == "alive" and lock.get("pid") == processes.session_pid() and not master_lock.owner_mismatch(lock, processes.session_pid()):
			return lock["name"]
	except Exception:
		pass
	return None


def _post_args(a):
	"""Arguments of `post` with the verified master as sender when `--from` is left out."""
	if a and a[0] != "--from":
		me = _default_sender()
		if me:
			return ["--from", me] + list(a)
	return list(a)


def device_name(name):
	"""Validate a manual device name before changing the registry."""
	if not re.fullmatch(r"[\w][\w .-]*", name) or not name.strip("0123456789. "):
		sys.exit("expected a device name, for example test-box")
	return name.strip()


def _agent_add_split(args):
	"""Extract work-dir, estimate and repeatable device options from agent-add."""
	args = list(args)
	opts = {"no_work_dir": "--no-work-dir" in args}
	while "--device" in args:
		opts.setdefault("devices", []).append(device_name(options._opt(args, "--device")))
	args = [a for a in args if a != "--no-work-dir"]
	opts["work_dir"] = options._opt(args, "--work-dir")
	opts["est"] = options._opt(args, "--est")
	for key in ("run-id", "worker-pid", "worker-start", "provider", "model", "effort", "context-limit"):
		value = options._opt(args, "--" + key)
		if value is not None:
			opts[key.replace("-", "_")] = value
	if "worker_pid" in opts:
		if not re.fullmatch(r"[0-9]+", opts["worker_pid"]):
			sys.exit("agent-add: --worker-pid needs a number")
		opts["worker_pid"] = int(opts["worker_pid"])
	if any(k in opts for k in ("worker_pid", "worker_start", "provider", "model", "effort")) and not opts.get("run_id"):
		sys.exit("agent-add: external observations require --run-id")
	if opts["est"] and not re.fullmatch(r"[0-9][0-9a-zA-Z.]*", opts["est"]):
		sys.exit("agent-add: --est needs a duration such as 30m or 2h")
	return args, opts


def _check_claim(a):
	"""claim: exactly one NAME that is no option."""
	return "NAME" if len(a) != 1 or a[0].startswith("-") else None


def _check_post(a):
	"""post: --from NAME and the text (the verified master is the default sender)."""
	a = _post_args(a)
	if a[:1] != ["--from"]:
		return "--from NAME"
	if len(a) < 2:
		return "NAME"
	return "TEXT" if len(a) < 3 else None


def _check_proc_add(a):
	"""proc-add: --from NAME PID "WHAT IT DOES"."""
	for i, w in enumerate(("--from", "NAME", "PID", "WHAT IT DOES")):
		if len(a) <= i or (i == 0 and a[0] != "--from"):
			return w
	return "PID must be a number, got " + a[2] if not _has_int(a[2]) else None


def _check_agent_add(a):
	"""agent-add: --from NAME AGENT "WHAT IT DOES" --status FILE, optionally --task N[,N]."""
	a = _agent_add_split(a)[0]
	if a[:1] != ["--from"]:
		return "--from NAME"
	for i, w in ((1, "NAME"), (2, "AGENT"), (3, "WHAT IT DOES")):
		if len(a) <= i:
			return w
	if len(a) < 5 or a[4] != "--status":
		return "--status FILE"
	if len(a) < 6:
		return "FILE after --status"
	if len(a) == 6:
		return None
	if a[6] == "--task":	# 10.2.0
		return "N[,N] after --task" if len(a) == 7 else (None if len(a) == 8 else "too many arguments (quote the text)")
	return "too many arguments (quote the text)"


def _check_agent_done(a):
	"""agent-done: the agent name."""
	return "AGENT" if not a else None


def _check_ack(a):
	"""ack: one number."""
	return "N (a number)" if len(a) != 1 or not _has_int(a[0]) else None


def _check_proc_wait(a):
	"""proc-wait: numeric PIDs; for one wait also --file F with --match REGEX and --timeout SECONDS."""
	try:
		_one_wait_args(a)
	except ValueError as exc:
		return str(exc)
	return None


def _one_wait_args(a):
	"""-> (pids, file or None, compiled pattern or None, seconds) of the proc-wait arguments; ValueError says what is wrong.
	The default of 540 s ends before the 10-minute limit of a foreground command."""
	pids, values, rest = [], {}, list(a)
	while rest:
		x = rest.pop(0)
		if x in ("--file", "--match", "--timeout"):
			if not rest:
				raise ValueError("a value after " + x)
			values[x] = rest.pop(0)
		elif _has_int(x):
			pids.append(int(x))
		else:
			raise ValueError("PIDs must be numbers, got " + x)
	if ("--file" in values) != ("--match" in values):
		raise ValueError("--file and --match belong together")
	if values and not pids and "--file" not in values:
		raise ValueError("a PID or --file with --match to wait for")
	if any(p <= 0 for p in pids) and values:
		raise ValueError("PIDs must be positive")
	try:
		limit = float(values.get("--timeout", 540))
		pattern = re.compile(values["--match"]) if "--match" in values else None
	except (ValueError, re.error):
		raise ValueError("--timeout takes seconds and --match a regular expression") from None
	if not 0 <= limit < float("inf"):
		raise ValueError("--timeout takes seconds")
	return pids, values.get("--file"), pattern, limit


def _check_caffeine(a):
	"""caffeine: MINUTES (a number), stop or status."""
	return "MINUTES must be a number, got " + a[0] if a and a[0] not in ("stop", "status") and not _has_num(a[0]) else None


def _check_after_demo(a):
	"""after-demo: a numeric value after --pid."""
	return "a numeric PID after --pid" if _opt_value_missing(a, "--pid", _has_int) else None


def _check_tokens(a):
	"""tokens: a number after --days."""
	return "a number after --days" if _opt_value_missing(a, "--days", _has_num) else None


def _check_close_status(a):
	"""close-status: a number after --min-hours of the --all form."""
	return "a number after --min-hours" if a[:1] == ["--all"] and _opt_value_missing(a, "--min-hours", _has_num) else None


def _check_q_reply(a):
	"""q-reply: a question number and the response."""
	return "question number or text" if not a or not re.fullmatch(r"[Qq]?[1-9][0-9]*", a[0]) or len(a) < 2 else None


def _check_q_reopen(a):
	"""q-reopen: a question number."""
	return "question number or text" if not a or not re.fullmatch(r"[Qq]?[1-9][0-9]*", a[0]) else None


def _numbered(letter, text):
	"""Check for `NAME N [TEXT]`: N is a question/task number written 12 or LETTER12; TEXT true = a second argument is needed."""
	def check(a):
		"""Missing part of a command with a leading item number."""
		if not a or item_number(a[0]) is None:
			return "N (a number, e.g. 12 or %s12)" % letter
		return "the text" if text and len(a) < 2 else None
	return check


def _check_t_amend(a):
	"""t-amend: a task number and the text."""
	return "a task number and the text" if len(a) < 2 or item_number(a[0]) is None else None


def _check_t_done(a):
	"""Accept the single-task form or comma-separated task numbers."""
	if a and "," in a[0]:
		if not all(item_number(n) is not None for n in a[0].split(",")):
			return "N[,N] (comma-separated task numbers)"
		return "the text" if len(a) < 2 else None
	return _check_t_number_text(a)


def _single_number(letter):
	"""Check for `NAME N`: exactly one question/task number."""
	def check(a):
		"""Missing part of a command with exactly one item number."""
		return "N (a number, e.g. 12 or %s12)" % letter if len(a) != 1 or item_number(a[0]) is None else None
	return check


def _check_q_picture(a):
	"""q-picture: a question number and at least one picture path."""
	return "a question number and at least one picture path" if len(a) < 2 or not re.fullmatch(r"[Qq]?[0-9]+", a[0]) else None


def _check_job_first(a):
	"""brief, brief-check, brief-launch: a job name that is no option."""
	return "JOB" if not a or a[0].startswith("-") else None


def _check_archive(a):
	"""archive: a job name or --orphaned-before."""
	return "JOB" if not a else None


# the checks of the table rows that take an item number, made once from the factories above
_check_q_number_text = _numbered("Q", True)
_check_q_number = _numbered("Q", False)
_check_t_number_text = _numbered("T", True)
def _check_q_show(a):
	"""q-show: one question number, optionally --full."""
	return _single_number("Q")([x for x in a if x != "--full"])


_check_q_one = _single_number("Q")
_check_t_one = _single_number("T")
