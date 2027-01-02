"""Messages of the master to a running agent, one file per message in the mailbox WORK/mail of its job.

new/ waits, done/ reached the agent (NAME.at = when and how), bad/ unreadable, late/ left over at the next start, unconfirmed/
taken by a reader that ended before it confirmed the delivery,
next/ held by the launcher for a follow-up run. `run` names the present run; a message is for one run only. How an agent gets
them is a property of its provider (AGENT_MAIL): "hook" = the host runs this file after tool calls and at the end of a turn,
"mailbox" = the agent runs `master.py agent-mail` between its steps, "" = not at all.

Run as a file: the delivery hook, `mailbox.py PROVIDER BOX` with the hook payload on stdin. Any error: the agent goes on.
"""
import json
import os
from pathlib import Path
import shlex
import sys
import time

if __name__ == "__main__":	# the delivery hook
	sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from smk.base import platform_compat as PC
from smk.base.errors import KitError

KIT_DIR = Path(__file__).resolve().parents[2]
MAX_MESSAGE = 8000	# characters of one message
MAX_GIVEN = 9000	# hosts cut injected text at about 10,000 characters
HEAD = ("MESSAGE FROM THE MASTER (sent %s). It counts: your brief stays valid unless the message changes it. "
        "Act on it now, then go on.\n\n%s")


def _messages(folder):
	"""Both generations share the existing filename order and claim directories."""
	return [p for p in folder.glob("*.msg*") if p.name.endswith((".msg", ".msg.json"))]


def _generation(path):
	return path.name.removesuffix(".json").removesuffix(".msg").partition(".")[2]


def _message(path, *, errors="strict"):
	"""Read only the new suffix as JSON, even when a legacy message looks like JSON."""
	if not path.name.endswith(".json"):
		return path.read_bytes().decode("utf-8", errors)
	from smk.base import versions, local_rows
	row = versions.loads(path.read_bytes())
	versions.check_version(row)
	versions.check(row, local_rows.FIELDS["mailbox message"])
	if row["run_id"] != _generation(path):
		raise ValueError("Message run mismatch")
	return row["text"]


def _receipt(path, how):
	from smk.base import timefmt
	stamp = timefmt.format_local(offset=True)
	text = json.dumps(dict(schema=1, ts=stamp, how=how)) if path.name.endswith(".json") else timefmt.format_local() + " " + how
	PC.state_files().write_file(str(path) + ".at", text + "\n")


def _delivery(path):
	from smk.base import versions, local_rows
	text = Path(str(path) + ".at").read_text(encoding="utf-8").strip()
	if not path.name.endswith(".json"):
		return text
	row = versions.loads(text)
	versions.check_version(row)
	versions.check(row, local_rows.FIELDS["mailbox receipt"])
	return row["ts"] + " " + row["how"]


def box_of(work):
	return Path(work) / "mail"


def _preflight(paths):
	"""Leave every message in place when this reader cannot handle its format."""
	for path in paths:
		if path.name.endswith(".json"):
			try:
				_message(path)
				if os.path.exists(str(path) + ".at"):
					_delivery(path)
			except (OSError, ValueError):
				continue	# missing or damaged mail follows the ordinary recovery path


def prepare(work):
	"""-> the mailbox of WORK, ready for a new run: what the run before never got is moved to late/."""
	box = box_of(work)
	for name in ("new", "tmp", "done", "bad", "late", "unconfirmed", "next"):
		(box / name).mkdir(parents=True, exist_ok=True)
	for folder in ("new", "done", "next"):
		_preflight(_messages(box / folder))
	token = box / "tmp" / "run"
	token.write_text(os.urandom(6).hex(), encoding="utf-8")
	PC.replace_atomic(token, box / "run")	# first: a send for the run before cannot reach this one
	for path in _messages(box / "done"):
		if not os.path.exists(str(path) + ".at"):
			PC.replace_atomic(path, box / "unconfirmed" / path.name)
	for path in _messages(box / "new"):
		PC.replace_atomic(path, box / "late" / path.name)
	stranded = 0
	for path in _messages(box / "next"):
		mark = Path(str(path) + ".by")
		try:
			holder = int(mark.read_text(encoding="utf-8"))
		except (FileNotFoundError, ValueError):
			holder = None	# interrupted before the mark
		except OSError:	# not readable now: the holder may live
			continue
		if holder != os.getpid() and (holder is None or PC.pid_alive(holder) is False):
			PC.replace_atomic(path, box / "unconfirmed" / path.name)
			mark.unlink(missing_ok=True)
			stranded += 1
	if stranded:
		print("agent message: %d of an interrupted follow-up, delivery not confirmed: check before sending again (%s)"
		      % (stranded, box / "unconfirmed"), file=sys.stderr)
	return box


def hook_command(box, provider):
	"""The delivery hook: a POSIX shell line (no Python starts without a message), on Windows the argv list."""
	run = [sys.executable, "-I", str(Path(__file__).resolve()), provider, str(box)]
	if PC.is_windows():
		return run	# started without a shell (exec form): Git Bash and PowerShell quote differently
	return 'for message in %s/*.msg*; do [ -f "$message" ] || continue; %s || true; break; done' % (shlex.quote(str(box / "new")), " ".join(map(shlex.quote, run)))


def instructions(provider, job, root=None):
	"""-> the lines of an agent run about messages, for the provider object PROVIDER."""
	master = '"%s" -I "%s"' % (sys.executable, KIT_DIR / "master.py")
	if provider.AGENT_RELATIVE_PATHS and PC.is_windows():
		master = "& '%s' -I '%s'" % (sys.executable.replace("'", "''"), str(KIT_DIR / "master.py").replace("'", "''"))
	elif root is not None and provider.AGENT_RELATIVE_PATHS:
		try:
			master = 'python3 -I "%s"' % os.path.relpath(KIT_DIR / "master.py", root)
		except ValueError:
			pass	# keep the absolute launcher
	lines = ["## Messages between you and the master\n"]
	if provider.AGENT_MAIL == "hook":
		lines.append("- Messages of the master can arrive between two tool calls (MESSAGE FROM THE MASTER). They count: the brief\n"
		             "  stays valid unless a message changes it.\n")
	elif provider.AGENT_MAIL == "mailbox":
		lines.append("- The master can send you messages; you must fetch them. Run `%s agent-mail` after each step of your work\n"
		             "  and once more before your final answer (it prints nothing when there is none). A message counts: the brief stays\n"
		             "  valid unless the message changes it.\n" % master)
	lines.append('- To ask the master: `%s post --from %s "QUESTION: ..."` (or "BLOCKED: ..."), then go on with the work that does\n'
	             "  not depend on the answer%s.\n" % (master, job, "; the answer arrives as such a message" if provider.AGENT_MAIL else ""))
	return ("".join(lines) + "\n").encode("utf-8")


def _size(text):
	"""The length of TEXT as hosts count it (UTF-16 units: an emoji is two)."""
	return len(text.encode("utf-16-le", "surrogatepass")) // 2


def run_of(box):
	"""The token of the run that BOX serves now; "" for a mailbox without one."""
	try:
		return (Path(box) / "run").read_text(encoding="utf-8").strip()
	except FileNotFoundError:
		return ""


def _of(box, folder, *runs):
	"""-> the messages in FOLDER of BOX that were sent to one of the RUNS ("" = no run named)."""
	return [p for p in _messages(box / folder) if _generation(p) in runs]


def undelivered(box, run):
	"""-> the messages for the run RUN that never reached a reader."""
	return _of(box, "new", "", run) + _of(box, "late", run)


def unconfirmed(box, run):
	"""-> the messages for the run RUN that a reader took and never confirmed."""
	return [p for p in _of(box, "done", "", run) if not os.path.exists(str(p) + ".at")] + _of(box, "unconfirmed", run)


def carry(box, run):
	"""-> [{"text", "mail"}] of the messages for the run RUN that reached no reader, each claimed (moved to next/) for a follow-up run."""
	rows = []
	pending = sorted(undelivered(box, run), key=lambda p: p.name)
	_preflight(pending)
	for path in pending:
		held = box / "next" / path.name
		try:
			held.parent.mkdir(exist_ok=True)	# a box of an earlier kit
			os.rename(path, held)
		except OSError:
			continue	# a reader or the sender took it
		Path(str(held) + ".by").write_text(str(os.getpid()), encoding="utf-8")
		try:
			text = _message(held)
			if not text.strip() or _size(text) > MAX_MESSAGE:
				raise ValueError("empty or too long")
		except (OSError, ValueError):
			PC.replace_atomic(held, box / "bad" / path.name)
			continue
		rows.append(dict(text=HEAD % (sent_at(path.name), text), mail=held))
	return rows


def settle(rows, delivered):
	"""Record what became of the messages that carry() claimed."""
	for row in rows:
		held = row["mail"]
		target = held.parent.parent / ("done" if delivered else "late") / held.name
		PC.replace_atomic(held, target)
		Path(str(held) + ".by").unlink(missing_ok=True)
		if delivered:
			_receipt(target, "in a follow-up run")


def send(box, text, run=None, *, agent=None, by="master"):
	"""Put TEXT into BOX as one file, written whole before it appears, for the run RUN (None = the present one). -> its name."""
	if not text.strip():
		raise ValueError("empty message, nothing sent")
	if _size(text) > MAX_MESSAGE:
		raise ValueError("message has %d characters, at most %d; put the rest into a file and name it" % (_size(text), MAX_MESSAGE))
	from smk.base import timefmt
	now = time.time_ns()
	run = run_of(box) if run is None else run
	data = json.dumps(dict(schema=1, ts=timefmt.format_local(offset=True), by=by, agent=agent or box.parent.name,
	                       run_id=run or "", text=text), ensure_ascii=False).encode("utf-8")
	name = "%s-%06d-%s%s.msg.json" % (time.strftime("%Y%m%d-%H%M%S", time.localtime(now // 10**9)), now // 1000 % 10**6, os.urandom(2).hex(),
	                             "." + run if run else "")
	tmp = box / "tmp" / name
	tmp.write_bytes(data)
	PC.replace_atomic(tmp, box / "new" / name)
	return name


def sent_at(name):
	return "%s-%s-%s %s:%s:%s" % (name[:4], name[4:6], name[6:8], name[9:11], name[11:13], name[13:15])


def take(box, emit, how):
	"""Hand the waiting messages, each once, to EMIT as one text (the move to done/ claims them); HOW goes into the delivery record.
	When EMIT raises, they wait again."""
	taken, texts, size = [], [], 0
	run = run_of(box)
	pending = sorted(_messages(box / "new"))
	_preflight(pending)
	for path in pending:
		if _generation(path) not in ("", run):	# sent to the run before
			try:
				PC.replace_atomic(path, box / "late" / path.name)
			except OSError:
				pass
			continue
		done = box / "done" / path.name
		try:
			os.rename(path, done)
		except OSError:
			continue	# a parallel call took it
		try:
			text = _message(done)
			if not text.strip() or _size(text) > MAX_MESSAGE:
				raise ValueError("empty or too long")
		except (OSError, ValueError):
			PC.replace_atomic(done, box / "bad" / path.name)
			continue
		part = HEAD % (sent_at(path.name), text)
		added = _size(part) + (2 if texts else 0)	# the blank line between two
		if texts and size + added > MAX_GIVEN:
			PC.replace_atomic(done, path)	# the next call
			break
		taken.append(done)
		texts.append(part)
		size += added
	if not texts:
		return
	try:
		emit("\n\n".join(texts))
		sys.stdout.flush()
	except BaseException:
		for done in taken:
			PC.replace_atomic(done, box / "new" / done.name)
		raise
	for done in taken:
		_receipt(done, how)


def hook(provider, box, data):
	"""One hook call of the provider object PROVIDER with the payload DATA."""
	event = data.get("hook_event_name")
	if event not in provider.AGENT_MAIL_EVENTS or data.get("agent_id"):	# a sub-agent of the agent gets nothing
		return
	take(box, lambda text: provider.emit_context(None, event, text), event)


def listing(box):
	"""-> one line per message, oldest first."""
	rows = []
	for folder, state in (("new", "waiting"), ("done", "delivered"), ("bad", "UNREADABLE, not delivered"),
	                      ("late", "NOT delivered before the run ended"), ("unconfirmed", "taken, delivery not confirmed"),
	                      ("next", "held for a follow-up run")):
		for path in _messages(box / folder):
			note = state
			if folder == "done":
				try:
					note = "delivered " + _delivery(path)
				except (OSError, ValueError, KitError):
					note = "taken, delivery not confirmed"
			try:
				text = " ".join(_message(path, errors="replace").split())
			except (ValueError, KitError):
				note, text = "UNREADABLE, not delivered", ""
			except OSError:
				continue	# taken while the list was made
			rows.append((path.name, "sent %s | %s | %s" % (sent_at(path.name), note, text[:80])))
	return [row for _name, row in sorted(rows)]


def main(argv):
	try:
		import providers as P
		hook(P.get_provider(argv[0]), Path(argv[1]), json.loads(sys.stdin.buffer.read().decode("utf-8", "replace")))
	except Exception as exc:
		print("agent mail: %s" % exc, file=sys.stderr)
	return 0


if __name__ == "__main__":
	main(sys.argv[1:])	# never fails the hook
