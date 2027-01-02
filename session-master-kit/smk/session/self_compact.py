"""Self-compaction of hosts without a mod: the marker at the end of an answer, one compaction, one nudge, the record of its kind.

Codex: the Stop hook (`on_stop`) starts `master.py self-compact`, which calls the provider once the turn has ended. OpenCode: its
plugin starts the same command. Copilot CLI: its extension makes the call itself and asks the command for the plan.
A call that fails is one line in <state>/self-compact.log: nothing is repeated.
"""
import json
import os
import re
import subprocess
import sys
import time

from smk.base import platform_compat as PC
from smk.session import home
from smk.session.home import P

MIN_TOKENS = 100000	# below this there is nothing worth compacting; it also makes a loop impossible
NUDGE = ("The conversation was compacted at your own request. Go on with the open next step now; "
         "read the handover file first if the summary leaves anything unclear. "
         "If nothing can be done now, say in one line what you are waiting for.")
LOG = "self-compact.log"
LOCK_SECONDS = 900	# a lock left by a worker that died is taken over after this


def log(line):
	"""Append one line to <state>/self-compact.log; errors are ignored."""
	try:
		os.makedirs(home.STATE, exist_ok=True)
		with open(os.path.join(home.STATE, LOG), "a", encoding="utf-8") as f:
			f.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), " ".join(str(line).split())[:300]))
	except OSError:
		pass


def enabled():
	"""True when the setting "self_compaction" is on."""
	return P.self_compaction_on(P.saved_settings(home.STATE, home.CONFIG))


def _mark(session_id):
	"""Return the file that says the last call for SESSION_ID failed."""
	return P.get_provider(P.DEFAULT_PROVIDER).failure_mark(home.STATE, session_id)


def _failed(session_id, line):
	"""Log LINE and remember that SESSION_ID could not be compacted: its hard-limit reminder names /compact again."""
	log(line)
	try:
		os.makedirs(home.STATE, exist_ok=True)
		open(_mark(session_id), "w").close()
	except OSError:
		pass


def _ours(folder):
	"""True when FOLDER is this project's folder or lies below it."""
	return home.under(os.path.realpath(folder), os.path.realpath(home.PROJECT))


def record(provider, session_id, link, started, event="self"):
	"""Save that the compaction of SESSION_ID since STARTED (epoch) was asked for by the session; LINK is the host's id of it.

	EVENT "safety-net": made before the prompt cache ran out."""
	row = {"event": event, "provider": provider, "session_id": session_id, "id": link, "ts": started, "end": time.time()}
	try:
		os.makedirs(home.STATE, exist_ok=True)
		from smk.base import platform_compat
		platform_compat.state_files().append_jsonl(os.path.join(home.STATE, "compactions.jsonl"), [row])
		os.remove(_mark(session_id))	# it works again
	except OSError:
		pass


def _spawn(args):
	"""Start `master.py ARGS` on its own, so that the hook that asks for it can end."""
	subprocess.Popen([sys.executable, "-I", os.path.join(home.KIT_DIR, "master.py")] + args, cwd=home.PROJECT,
	                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **PC.detach_kwargs())


def on_stop(protocol, data):
	"""Stop hook: start the compaction of a session whose host compacts from this hook; True when one was started (fails open)."""
	try:
		prov = next((p for p in P.iter_providers() if p.SELF_COMPACT == "hook" and p.sent_stop(protocol, data)), None)
		sid = data.get("session_id")
		if not prov or not sid or data.get("agent_id"):
			return False
		path = os.path.expanduser(data.get("transcript_path") or "")
		path = path if path and os.path.isfile(path) else None
		if path and P.is_agent_transcript(path):
			return False
		answer = data.get("last_assistant_message") or (P.last_assistant_text(path) if path else "")
		if not prov.asks_compaction(answer) or not enabled():
			return False
		tokens = P.last_context_tokens(path, main_only=True) if path else 0
		if (tokens or 0) < MIN_TOKENS:
			log("%s %s: skipped, the context is still small" % (prov.NAME, sid))
			return False
		problem = prov.self_compaction_problem()
		if problem:
			log("%s %s: %s" % (prov.NAME, sid, problem))
			return False
		try:
			_spawn(["self-compact", "--provider", prov.NAME, "--session", str(sid)])
		except OSError as ex:
			_failed(sid, "%s %s: not done: %s" % (prov.NAME, sid, ex))
			return False
		return True
	except Exception as ex:
		log("stop hook: %s: %s" % (type(ex).__name__, ex))
		return False


def _lock(session_id):
	"""Take the per-session lock of a running request; return its path, or None when another one holds it."""
	path = _mark(session_id)[:-len("failed")] + "lock"
	os.makedirs(home.STATE, exist_ok=True)
	guard = open(path + ".guard", "a")	# held until _unlock or the end of the process: one caller judges a stale lock
	if not PC.lock_try(guard):
		guard.close()
		return None
	try:
		if time.time() - os.path.getmtime(path) > LOCK_SECONDS:
			os.remove(path)
	except OSError:
		pass
	try:
		os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
	except FileExistsError:
		guard.close()
		return None
	_GUARDS[path] = guard
	return path


def _unlock(path):
	"""Remove the lock file PATH and release its guard."""
	try:
		os.remove(path)
	except OSError:
		pass
	guard = _GUARDS.pop(path, None)
	if guard:
		guard.close()


_GUARDS = {}


def run(name, session_id):
	"""Compact SESSION_ID of provider NAME through its own call, then nudge it once; returns True when it was compacted."""
	lock = None
	try:
		prov = P.get_provider(name)
		if not enabled():
			return False
		lock = _lock(session_id)
		if not lock:
			return False
		started = time.time()

		def done(link):
			"""Record the compaction before the nudge, so that a failed nudge does not lose it."""
			record(name, session_id, link, started)
			log("%s %s: compacted on request (%s)" % (name, session_id, link))

		outcome = prov.self_compact(session_id, NUDGE, MIN_TOKENS, enabled, done, _ours)
		if isinstance(outcome, str):	# asked for, but not to be done: not a failure
			log("%s %s: skipped, %s" % (name, session_id, outcome))
			return False
		return outcome
	except Exception as ex:	# one line, no repeat: the session goes on as it was
		_failed(session_id, "%s %s: not done: %s: %s" % (name, session_id, type(ex).__name__, ex))
		return False
	finally:
		if lock:
			_unlock(lock)


def extension(name, session_id, tokens=None, done=False, failed=None, notes_check=None):
	"""The answers for a host extension that compacts itself: the plan before its call, or the outcome after it."""
	if failed is not None:
		_failed(session_id, "%s %s: not done: %s" % (name, session_id, failed))
		return {}
	if done:
		record(name, session_id, None, time.time())
		log("%s %s: compacted on request" % (name, session_id))
		return {}
	prov = P.get_provider(name)
	reason = ("self-compaction is switched off" if not enabled() else
	          "the context is still small" if (tokens or 0) < MIN_TOKENS else prov.self_compaction_problem())
	if reason:
		log("%s %s: skipped, %s" % (name, session_id, reason))
		return {"compact": False, "reason": reason}
	if notes_check and (reason := notes_check(prov, session_id)):
		log("%s %s: skipped, %s" % (name, session_id, reason))
		return {"compact": False, "reason": reason}
	return {"compact": True, "nudge": NUDGE}


def command(args, notes_check=None):
	"""self-compact --provider NAME --session ID [--tokens N | --done | --failed TEXT]: see the module text."""
	opts, flags = {}, set()
	it = iter(args)
	for a in it:
		if a in ("--done", "--safety-net"):
			flags.add(a)
		else:
			opts[a] = next(it, "")
	name, sid = opts.get("--provider"), opts.get("--session")
	if not name or not sid or set(opts) - {"--provider", "--session", "--tokens", "--failed", "--started"}:
		print("usage: master.py self-compact --provider NAME --session ID [--tokens N | --done | --failed TEXT | --safety-net --started EPOCH]",
		      file=sys.stderr)
		return 2
	if "--safety-net" in flags:	# the mod compacted before the cache ran out: only the kind is saved
		started = opts.get("--started", "")
		record(name, sid, None, int(started) if re.fullmatch("[0-9]{1,12}", started) else time.time(), "safety-net")
		log("%s %s: compacted before the cache ran out" % (name, sid))
		return 0
	if P.get_provider(name).SELF_COMPACT == "extension":
		tokens = opts.get("--tokens", "")
		print(json.dumps(extension(name, sid, int(tokens) if re.fullmatch("[0-9]{1,12}", tokens) else 0,
		                           "--done" in flags, opts.get("--failed"), notes_check)))
		return 0
	return 0 if run(name, sid) else 1
