"""Feedback ledger: every feedback item the user saves (one JSON file each) is tracked until a check proves it was respected.

Ledger: <feedback dir>/ledger.json, one entry per item file: target, saved, counts, status, job, checked, result, note, announced.
Status:
  OPEN      new item with actionable entries, not verified yet     -> fix it (job), then `verify TARGET`
  FAIL      the check failed on the current target                 -> fix it, then `verify TARGET`
  PASS      the check passed (all items of the target hold)        -> done (`verify` re-checks when the target changes later)
  QUESTION  only question entries: needs an answer                 -> `ack FILE "what was answered"`
  WAIVED    user said ignore / item superseded                     -> `waive FILE "reason"` (quote the user)
  LEGACY    older than the ledger baseline, not tracked            -> `baseline` only
  EMPTY     nothing actionable and no question

Config: session-master-kit/session-master-config.json (or the older .claude/session-master-config.json), key "feedback_ledger" (all optional):
  {"dir": ".claude/feedback", "glob": "*.json",
   "target_field": "target",              dotted JSON path of the item's target (what the feedback is about); default: file name up to the last "-"
   "saved_field": "saved",                dotted path of the save time ("YYYY-MM-DD HH:MM[:SS]", text compare)
   "target_file_field": "",               optional dotted path of a file the check should get ({file}); default: the target itself
   "actionable_fields": ["issues"],       fields holding a list (length) or a number: any > 0 = OPEN
   "question_fields": ["questions"],      same, only these > 0 = QUESTION
   "verify": "python3 tools/check.py {target} {files}",   check command template (string, or {"TARGET": "...", "*": "..."})
   "verify_timeout": 600}
  {target} = the target, {file} = target file, {files} = the item files of the target (OPEN/FAIL/PASS, space separated).
  The template is split into words and run without a shell; a word that is exactly {files} becomes one argument per item file.
  Exit 0 = pass. Optional per-file lines `FAIL <item file name> ...` on stdout mark single items; exit != 0 without such lines fails all.
  Env FEEDBACK_DIR overrides "dir". Paths are relative to the project (the folder above session-master-kit/; elsewhere
  $CLAUDE_PROJECT_DIR, default: the current directory).

Usage:
  feedback-ledger.py scan                          add new item files (also done by every other command and the Stop hook)
  feedback-ledger.py baseline "YYYY-MM-DD HH:MM"   unresolved items saved before that time -> LEGACY (one-time start)
  feedback-ledger.py verify [TARGET ...|--open]    run the check per target on ALL its non-waived items; each item -> PASS/FAIL
  feedback-ledger.py assign TARGET|FILE JOB        note the job that fixes it (the Stop hook stops nagging about assigned items)
  feedback-ledger.py waive FILE "reason"   |   ack FILE "answer"
  feedback-ledger.py waive-before "YYYY-MM-DD HH:MM" "reason"   unresolved items saved before -> WAIVED
  feedback-ledger.py installed TARGET JOB [--superseded=FILE ...]   a fix was installed and its check passed: items -> PASS (superseded -> WAIVED)
  feedback-ledger.py open [--all]                  unresolved items (OPEN/FAIL/QUESTION); exit 1 if any
  feedback-ledger.py report                        one line per target with unresolved items: paste into the final report
  feedback-ledger.py stop-hook                     Claude Code Stop hook (master session): blocks ONCE per new unassigned item so it gets a
                                                   job (not again while stop_hook_active), else adds a one-line systemMessage (counts + up
                                                   to 8 targets without a job); fails open on any error
FILE = item file name (with or without .json) or full path.
"""
import datetime, glob, json, os, re, shlex, shutil, subprocess, sys, time

try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL
_KIT = globals().get("_KIT", _KL.KIT_DIR)
_KL.install()	# the standalone entry runs with the kit folder off sys.path
from smk.base import platform_compat  # noqa: E402
PC = sys.modules.setdefault("smk_platform_compat", platform_compat)

KIT_DIR = _KIT
# 10.0.0: installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
_PROVIDERS = []


def _providers():
	"""Return the providers/__init__.py module next to this script (loaded once), or None when it cannot be loaded."""
	if _PROVIDERS:
		return _PROVIDERS[0]
	try:
		mod = _KL.providers(_KIT)
	except Exception:
		mod = None
	_PROVIDERS.append(mod)
	return mod


def _load_kit_config(project, kit_dir):
	"""Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py next to this script."""
	mod = _providers()
	try:
		return mod.load_config(project, kit_dir) if mod else {}
	except Exception:
		return {}


PROJECT = os.path.dirname(KIT_DIR) if os.path.basename(KIT_DIR) == "session-master-kit" else ((_providers().env_project_dir() if _providers() else None) or os.getcwd())
CFG = _load_kit_config(PROJECT, KIT_DIR).get("feedback_ledger") or {}
if not isinstance(CFG, dict):
	CFG = {}
FDIR = os.path.join(PROJECT, os.environ.get("FEEDBACK_DIR") or CFG.get("dir") or os.path.join(_providers().default_project_dir() if _providers() else ".claude", "feedback"))
GLOB = CFG.get("glob", "*.json")
LEDGER = os.path.join(FDIR, "ledger.json")
UNRESOLVED = ("OPEN", "FAIL", "QUESTION")
SELF = globals().get("_SCRIPT", os.path.join(_KIT, "feedback-ledger.py"))


_STATE = {"read_failed": False, "snapshot": None}	# read_failed: the ledger file exists but could not be read, so it must not be overwritten


def now():
	"""Return the current local time as "YYYY-MM-DD HH:MM"."""
	return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def load():
	"""Return the ledger dict. A missing file gives {}. A corrupt file is moved to `ledger.json.corrupt-<time>`; an unreadable one is left untouched and save() then refuses to write."""
	try:
		with open(LEDGER, encoding="utf-8") as f:
			led = json.load(f)
		if not isinstance(led, dict):
			raise ValueError("not a JSON object")
	except FileNotFoundError:
		led = {}
	except ValueError:
		try:
			PC.replace_atomic(LEDGER, "%s.corrupt-%s" % (LEDGER, time.strftime("%Y%m%d-%H%M%S")))
			sys.stderr.write("feedback-ledger: ledger.json was corrupt; kept as ledger.json.corrupt-*; starting empty\n")
		except OSError:
			_STATE["read_failed"] = True
		led = {}
	except OSError as ex:
		sys.stderr.write("feedback-ledger: cannot read %s (%s); not writing it\n" % (LEDGER, ex))
		_STATE["read_failed"] = True
		led = {}
	_STATE["snapshot"] = json.dumps(led, indent=1, sort_keys=True)
	_STATE["base"] = json.loads(_STATE["snapshot"])
	return led


def _merge_into_disk(led):
	"""Return the ledger as it is on disk now with the fields this process changed since load() applied; another command that saved
	in between keeps its changes. A new item is taken whole when no other command saved it first. OSError when the file cannot be read."""
	status, disk, why = PC.state_files().load_json(LEDGER, dict)
	if status == "unreadable":
		raise OSError("%s could not be read (%s); nothing was saved" % (LEDGER, why))
	if status != "ok":
		return led
	base = _STATE.get("base") or {}
	for k, e in led.items():
		b, d = base.get(k), disk.get(k)
		if not isinstance(b, dict) or not isinstance(d, dict):
			disk[k] = e
			continue
		for fld, v in e.items():
			if b.get(fld) != v:
				d[fld] = v
	return disk


def save(led, wait=None):
	"""Write the ledger atomically (unique temp name, retry on Windows sharing violations), only when it changed since load() and the
	file was readable. Raises OSError when the lock is not free within WAIT seconds (default state_files.COMMAND_WAIT)."""
	text = json.dumps(led, indent=1, sort_keys=True)
	if _STATE["read_failed"] or text == _STATE["snapshot"]:
		return
	sf = PC.state_files()
	with sf.locked(LEDGER, sf.COMMAND_WAIT if wait is None else wait):
		merged = dict(_merge_into_disk(led))
		led.clear()
		led.update(merged)
		text = json.dumps(led, indent=1, sort_keys=True)
		sf.write_json(LEDGER, led, indent=1, sort_keys=True)
	_STATE["snapshot"] = text


def _verify_argv(tpl, target, tfile, paths):
	"""Return the verify command as an argument list (it runs without a shell): TPL is split into words and each placeholder is
	filled inside its word, so item names from a feedback file are never interpreted by a shell; a word that is exactly {files}
	becomes one argument per item file."""
	argv = []
	for w in PC.split_command(tpl):
		if len(w) > 1 and w[0] == w[-1] == '"':
			w = w[1:-1]	# Windows split keeps the quotes
		if w == "{files}":
			argv.extend(paths)
		else:
			argv.append(w.replace("{target}", target).replace("{file}", tfile).replace("{files}", " ".join(paths)))
	return argv


def dig(d, path, default=""):
	"""Return the value at the dotted PATH inside the nested dict D, or DEFAULT when any step is missing."""
	for k in str(path).split("."):
		if not isinstance(d, dict) or k not in d:
			return default
		d = d[k]
	return d


def count_of(d, fields):
	"""Return the sum over FIELDS of D: list/dict lengths and plain numbers count, everything else is 0."""
	n = 0
	for f in fields:
		v = dig(d, f, 0)
		n += len(v) if isinstance(v, (list, dict)) else (v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0)
	return int(n)


def scan(led):
	"""Add every new item file of the feedback folder to the ledger LED (status OPEN, QUESTION or EMPTY); return the added file names."""
	added = []
	act = CFG.get("actionable_fields", ["issues"])
	que = CFG.get("question_fields", ["questions"])
	for p in sorted(glob.glob(os.path.join(FDIR, GLOB))):
		f = os.path.basename(p)
		if f == "ledger.json" or f in led:
			continue
		try:
			with open(p, encoding="utf-8") as fh:
				d = json.load(fh)
		except (OSError, ValueError):
			continue
		if not isinstance(d, dict):
			continue
		c = {"actionable": count_of(d, act), "questions": count_of(d, que)}
		st = "OPEN" if c["actionable"] else ("QUESTION" if c["questions"] else "EMPTY")
		target = dig(d, CFG.get("target_field", "target")) or f.rsplit("-", 1)[0]
		led[f] = {"target": str(target), "file": str(dig(d, CFG["target_file_field"])) if CFG.get("target_file_field") else "",
		          "saved": str(dig(d, CFG.get("saved_field", "saved"))), "counts": c, "status": st, "job": "", "checked": "",
		          "result": "", "note": "", "announced": False, "added": now()}
		_STATE.setdefault("base", {})[f] = dict(led[f])	# another command may find the same item: only what changes after this is ours
		added.append(f)
	return added


def key(led, ref):
	"""Return the ledger key (file name with .json) for REF, or exit when the ledger has no such item."""
	f = os.path.basename(ref)
	if not f.endswith(".json"):
		f += ".json"
	if f not in led:
		sys.exit("no such item in the ledger: %s" % f)
	return f


def template_for(target):
	"""Return the configured verify command template for TARGET (a plain string, or the dict entry for the target or `*`), or None."""
	v = CFG.get("verify")
	if isinstance(v, dict):
		return v.get(target) or v.get("*")
	return v


def _names_in(text, files):
	"""[(place, -length, item)] of the FILES that stand in TEXT as whole names, each at its first place."""
	found = ((re.search(r"(?:^|[\s/\\])(" + re.escape(f) + r")(?=[\s:]|$)", text), f) for f in files)
	return [(m.start(1), -len(f), f) for m, f in found if m]


def _failed_text(line):
	"""What stands behind FAIL in the output LINE `FAIL [folder/]name ...` of a check, "" for another line."""
	words = line.split(None, 1)
	return words[1].strip() if len(words) == 2 and words[0] == "FAIL" else ""


def _failed_files(line, files):
	"""Each of FILES that the output LINE `FAIL [folder/]name ...` of a check can mean (names and folders may hold spaces and commas). A name
	stands at the start of the line or behind its folder, and what follows it never counts; of two names that both fit there, both are meant."""
	rest = _failed_text(line)
	if not rest:
		return set()

	def at(place):
		return {f for f in files if rest.startswith(f, place) and rest[place + len(f):][:1].strip() in ("", ":")}

	for folder in dict.fromkeys((FDIR, os.path.abspath(FDIR), os.path.realpath(FDIR))):	# the name as the check got it
		prefix = os.path.join(folder, "")
		if rest.startswith(prefix) and at(len(prefix)):
			return at(len(prefix))
	word = rest.split(None, 1)[0]
	found = at(0) | at(max(word.rfind("/"), word.rfind("\\")) + 1)
	if found:
		return found
	named = sorted(_names_in(rest, files))	# another folder with spaces: the first name in the line
	if not named or re.search(r"\.json(?=[\s:,;])", rest[:named[0][0]]):	# another item stands first: this one is only mentioned
		return set()
	return {f for place, _, f in named if place == named[0][0]}


def verify(led, targets):
	"""Run the verify command per target on all its open items, mark each item PASS or FAIL and return 1 when any check failed."""
	rc_all = 0
	for t in targets:
		files = sorted(f for f, e in led.items() if e["target"] == t and e["status"] in ("OPEN", "FAIL", "PASS"))
		if not files:
			print("%s: no items to verify" % t)
			continue
		tpl = template_for(t)
		if not tpl:
			print("%s: no verify command configured (feedback_ledger.verify)" % t)
			rc_all = 1
			continue
		tf = led[files[-1]].get("file") or t
		cmd = _verify_argv(tpl, t, tf, [os.path.join(FDIR, f) for f in files])
		if not shutil.which(cmd[0] if cmd else ""):	# a shell builtin or alias: the platform shell runs it, with the item names quoted
			if PC.is_windows() and any(c in "".join(cmd) for c in '&|<>^%"'):
				print("%s: verify command is not an executable and an item name has shell characters; not run" % t)
				rc_all = 1
				continue
			cmd = tpl.replace("{target}", PC.quote_arg(t)).replace("{file}", PC.quote_arg(tf)) \
			         .replace("{files}", " ".join(PC.quote_arg(os.path.join(FDIR, f)) for f in files))
		try:
			r = PC.run_shell_capture(cmd, timeout=float(CFG.get("verify_timeout", 600)), cwd=PROJECT)
		except Exception as ex:
			print("%s: verify could not run: %s" % (t, PC.subprocess_error(ex)))
			rc_all = 1
			continue
		bad = set()
		for line in r.stdout.splitlines():
			names = _failed_files(line, files)
			if names:
				bad.update(names)
			elif r.returncode:	# whose failure that is cannot be told: no item in it passes
				bad.update(f for _, _, f in _names_in(_failed_text(line), files))
		fail_all = r.returncode != 0 and not bad
		for f in files:
			e = led[f]
			failed = fail_all or f in bad
			e["status"] = "FAIL" if failed else "PASS"
			e["checked"] = now()
			e["result"] = ("exit %d" % r.returncode) if fail_all else ("fail" if failed else "ok")
			print("%-6s %s %s" % (e["status"], f, e["result"]))
		if r.returncode or bad:
			rc_all = 1
	return rc_all


def unresolved(led):
	"""Return the sorted (file, entry) pairs whose status is OPEN, FAIL or QUESTION."""
	return sorted((f, e) for f, e in led.items() if e["status"] in UNRESOLVED)


def report_lines(led):
	"""Return one summary line per target that still has unresolved items (statuses, assigned jobs)."""
	by = {}
	for f, e in unresolved(led):
		by.setdefault(e["target"], []).append(e)
	lines = []
	for t, es in sorted(by.items()):
		sts = ",".join(sorted({e["status"] + (" " + e["result"] if e["result"] else "") for e in es}))
		jobs = ",".join(sorted({e["job"] for e in es if e["job"]})) or "NO JOB"
		lines.append("%s: %d item(s) %s; job %s" % (t, len(es), sts, jobs))
	return lines


def stop_hook():
	"""Stop hook: block once per new unassigned item so it gets a fix job, otherwise print a one-line count of unresolved feedback."""
	from smk.base import suspension
	if suspension.active():
		return 0
	try:
		data = json.load(sys.stdin)
	except ValueError:
		data = {}
	if not isinstance(data, dict):
		data = {}
	led = load()
	scan(led)
	new = [f for f, e in unresolved(led) if not e["job"] and not e["announced"]]
	if new and not data.get("stop_hook_active"):
		for f in new:
			led[f]["announced"] = True
		save(led, PC.state_files().HOOK_WAIT)
		print(json.dumps({"decision": "block", "reason":
		      "FEEDBACK LEDGER: new feedback item(s) without a fix job: %s. Read each item, then start/assign a fix "
		      "(`python3 -I %s assign TARGET JOB`), or waive/ack it with the user's words. Mention them in your reply."
		      % (", ".join(new), PC.posix_path(os.path.relpath(SELF, PROJECT)))}))
		return
	save(led, PC.state_files().HOOK_WAIT)
	un = unresolved(led)
	if un:
		targets = sorted({e["target"] for f, e in un})
		nojob = sorted({e["target"] for f, e in un if not e["job"]})
		fails = sum(1 for f, e in un if e["status"] in ("OPEN", "FAIL"))
		print(json.dumps({"systemMessage": "FEEDBACK not yet respected: %d items on %d targets (%d need a fix, %d questions); "
		      "no job: %s%s. Details: python3 -I %s report" % (len(un), len(targets), fails, len(un) - fails,
		      ", ".join(nojob[:8]) or "-", " ..." if len(nojob) > 8 else "", PC.posix_path(os.path.relpath(SELF, PROJECT)))}))


def need(a, n, usage):
	"""Exit with a usage message unless A holds at least N arguments."""
	if len(a) < n:
		sys.stderr.write("usage: feedback-ledger.py %s\n" % usage)
		sys.exit(2)


def main():
	"""Run the command line (scan, baseline, verify, assign, waive, ack, installed, open, report, stop-hook); return the exit code."""
	a = sys.argv[1:]
	if not a or a[0] in ("-h", "--help"):
		print(__doc__)
		return 0
	cmd = a[0]
	if cmd == "stop-hook":
		try:
			stop_hook()
		except Exception:
			pass	# fail open: a hook error never blocks the session
		return 0
	led = load()
	for f in scan(led):
		print("NEW %s %s %s" % (led[f]["status"], f, led[f]["counts"]))
	rc = 0
	if cmd == "scan":
		pass
	elif cmd == "baseline":
		need(a, 2, 'baseline "YYYY-MM-DD HH:MM"')
		n = 0
		for f, e in led.items():
			if e["status"] in UNRESOLVED and e["saved"] and e["saved"][:16] < a[1]:
				e["status"] = "LEGACY"
				n += 1
		print("baseline %s: %d item(s) -> LEGACY" % (a[1], n))
	elif cmd == "waive-before":
		need(a, 3, 'waive-before "YYYY-MM-DD HH:MM" "reason"')
		n = 0
		for f, e in led.items():
			if e["status"] in UNRESOLVED and e["saved"] and e["saved"][:16] < a[1]:
				e["status"], e["note"] = "WAIVED", "%s waive-before %s: %s" % (now(), a[1], a[2])
				n += 1
		print("waived %d item(s) saved before %s" % (n, a[1]))
	elif cmd == "verify":
		targets = a[1:]
		if not targets or targets == ["--open"]:
			targets = sorted({e["target"] for f, e in unresolved(led) if e["status"] != "QUESTION"})
		rc = verify(led, targets)
	elif cmd == "installed":
		need(a, 3, "installed TARGET JOB [--superseded=FILE ...]")
		target, job = a[1], a[2]
		sup = {os.path.basename(x.split("=", 1)[1]) for x in a[3:] if x.startswith("--superseded=")}
		sup |= {s + ".json" for s in sup if not s.endswith(".json")}
		for f, e in led.items():
			if e["target"] != target or e["status"] not in ("OPEN", "FAIL", "PASS"):
				continue
			if f in sup:
				e["status"], e["note"] = "WAIVED", "%s superseded at install by %s" % (now(), job)
			else:
				e["status"], e["result"], e["checked"] = "PASS", "ok (install %s)" % job, now()
			e["job"] = e["job"] or job
		print("ledger: %s items updated after install by %s" % (target, job))
	elif cmd == "assign":
		need(a, 3, "assign TARGET|FILE JOB")
		ref, job = a[1], a[2]
		hits = [f for f, e in led.items() if e["target"] == ref and e["status"] in UNRESOLVED] or [key(led, ref)]
		for f in hits:
			led[f]["job"] = job
		print("assigned %s -> %s" % (", ".join(hits), job))
	elif cmd in ("waive", "ack"):
		need(a, 3, '%s FILE "%s"' % (cmd, "reason" if cmd == "waive" else "answer"))
		f = key(led, a[1])
		led[f]["status"] = "WAIVED" if cmd == "waive" else "PASS"
		led[f]["note"] = "%s %s: %s" % (now(), cmd, a[2])
		print("%s %s" % (led[f]["status"], f))
	elif cmd in ("open", "report"):
		if cmd == "report":
			for l in report_lines(led):
				print("FEEDBACK " + l)
		else:
			rows = sorted(led.items()) if "--all" in a else unresolved(led)
			for f, e in rows:
				print("%-8s %-55s %s %s job=%s %s" % (e["status"], f, e["counts"], e["result"], e["job"] or "-", e["note"]))
		rc = 1 if unresolved(led) else 0
		if not unresolved(led):
			print("all feedback items resolved")
	else:
		print(__doc__)
		rc = 2
	save(led)
	return rc


if __name__ == "__main__":
	try:
		sys.exit(main())
	except OSError as ex:
		sys.exit("feedback-ledger: %s" % ex)
