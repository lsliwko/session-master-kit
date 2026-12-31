"""Check the Apply button of the kit commands the page tells the user to run: the fixed list, both presses, refusals and failures."""
import os
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

case = tkit.temp_project("command-apply-")
root = Path(case.proj).resolve()
kit = tkit.copy_kit(root / "session-master-kit")
ok = tkit.ok
sys.path.insert(0, str(kit))
_KL = type(sys)("smk_kit_loader")	# as the kit's entry scripts set it up, for the modules of the actions
_KL.__file__ = str(kit / "kit_loader.py")
exec(compile((kit / "kit_loader.py").read_bytes(), _KL.__file__, "exec"), _KL.__dict__)
sys.modules["smk_kit_loader"] = _KL
_KL.install()
from smk.base import flat, platform_compat
flat.KL, flat.KIT = _KL, str(kit)
flat.MASTER = types.SimpleNamespace()
from smk.dashboard import actions_core, api_actions, api_core, command_apply, queue_api, shared

state, fake = root / "state", root / "fake-kit"
(state / "plugins" / "task_progress").mkdir(parents=True)
fake.mkdir()
log, mode = root / "runs.log", root / "mode"
# The fake master.py records its arguments, then does what the file `mode` says.
(fake / "master.py").write_text('''import os, sys, time
open(%r, "a").write(" ".join(sys.argv[1:]) + "\\n")
how = open(%r).read()
if how == "fail":
	sys.exit("skipped: unverified master")
while how == "wait" and not os.path.exists(%r):
	time.sleep(0.02)
print("done " + sys.argv[1])
''' % (str(log), str(mode), str(mode) + ".go"), encoding="utf-8")
copies = []
shared.M = types.SimpleNamespace(CONFIG={}, STATE=str(state), PROJECT=str(root), KIT_REL="session-master-kit")
shared.PC, shared.KIT_DIR = platform_compat, str(fake)
shared.ledger = types.SimpleNamespace(copies_lines=lambda: copies)
actions_core._master_env = lambda allow_offline=False: (dict(os.environ), None)


def reset(how="ok"):
	mode.write_text(how)
	Path(str(mode) + ".go").unlink(missing_ok=True)
	log.write_text("")
	command_apply._jobs.clear()
	copies[:] = ["PROJECT COPIES: not written yet -> master.py ledger-copies"]


context = dict(server_id="S1")
page = types.SimpleNamespace(headers={"Host": "127.0.0.1:1", "Origin": "http://127.0.0.1:1"})
foreign = types.SimpleNamespace(headers={"Host": "a", "Origin": "http://b"})
preview, apply = api_actions.post_tools_preview, api_actions.post_tools_apply


def send(fn, handler=page, **body):
	"""(status, data or error text) of the action FN."""
	try:
		return fn(context, dict({"server_id": "S1"}, **body), handler=handler)
	except api_core.ApiError as ex:
		return ex.status, ex.message


def finished(name):
	"""The state of the last run of NAME, once it ended: a run holds the lock of its command until then."""
	if not command_apply._locks[name].acquire(timeout=150):
		raise AssertionError(name + " did not end")
	command_apply._locks[name].release()
	return send(preview, tool=name)[1]["last"]


pause = state / "plugins" / "task_progress" / "task-loop-pause.json"
for name, args in (("ledger-copies", "ledger-copies"), ("perf", "perf"), ("task-loop-start", "task-loop start")):
	reset()
	pause.write_text("{broken")
	rc, plan = send(preview, tool=name)
	ok(rc == 200 and plan["command"] == "python3 -I session-master-kit/master.py " + args and plan["text"] and log.read_text() == "",
	   name + ": the preview shows the command and runs nothing", (rc, plan))
	ok(send(preview, handler=foreign, tool=name)[0] == 403, name + ": foreign origin refused")
	ok(send(apply, handler=foreign, tool=name, token=plan["token"])[0] == 403 and log.read_text() == "", name + ": Apply from another origin refused")
	ok(send(apply, tool=name, token="0")[0] == 409 and log.read_text() == "", name + ": a wrong token runs nothing")
	ok(send(apply, tool=name, token=plan["token"])[0] == 200, name + ": Apply starts it")
	last = finished(name)
	ok(last["exit_code"] == 0 and "done " in last["output"] and log.read_text() == args + "\n", name + ": the right command ran", (last, log.read_text()))
	reset("fail")
	plan = send(preview, tool=name)[1]
	send(apply, tool=name, token=plan["token"])
	last = finished(name)
	ok(last["exit_code"] == 1 and "unverified master" in last["output"], name + ": a failing command shows its error", last)
	reset("wait")
	plan = send(preview, tool=name)[1]
	ok(send(apply, tool=name, token=plan["token"])[0] == 200, name + ": first press")
	rc, text = send(apply, tool=name, token=plan["token"])
	ok(rc == 409 and "already running" in text, name + ": second press refused", (rc, text))
	Path(str(mode) + ".go").write_text("")
	finished(name)
	ok(log.read_text().count("\n") == 1, name + ": one run", log.read_text())

reset()
for bad in ("queue", "perf; id", "ledger-copies --restore x"):
	ok(send(preview, tool=bad)[0] == 409 and send(apply, tool=bad, token="0")[0] == 409, "not in the list: " + bad)
ok(send(preview, tool="perf", command="id")[0] == 400 and log.read_text() == "", "no text from the page")
copies[:] = []
ok(send(preview, tool="ledger-copies")[0] == 409, "ledger-copies: refused once the panel no longer shows the line")
pause.write_text('{"stopped": true}')
ok(send(preview, tool="task-loop-start")[0] == 409, "task-loop start: refused while the pause file is readable")

ok({name: row[0] for name, row in command_apply.COMMANDS.items()} == {"ledger-copies": ("ledger-copies",), "perf": ("perf",),
   "task-loop-start": ("task-loop", "start")}, "the table holds exactly these names and commands", command_apply.COMMANDS)

# the reason of a command is looked at again at Apply
for name, gone in (("task-loop-start", lambda: pause.write_text('{"stopped": true}')), ("ledger-copies", lambda: copies.clear())):
	reset()
	pause.write_text("{broken")
	rc, plan = send(preview, tool=name)
	gone()
	rc, text = send(apply, tool=name, token=plan["token"])
	ok(rc == 409 and "no longer asks" in text and log.read_text() == "" and name not in command_apply._jobs
	   and not command_apply._locks[name].locked(), name + ": no longer asked for at Apply: nothing runs", (rc, text))

# what the task loop itself cannot read is offered for repair, a stop and a session pause are not
for text, asks in (("{}", True), ("[]", True), ('{"stopped": false}', True), ('{"stopped": true}', False),
                   ('{"pid": 1, "lstart": "x", "fence_token": 2}', False)):
	reset()
	pause.write_text(text)
	rc = send(preview, tool="task-loop-start")[0]
	ok(rc == (200 if asks else 409), "pause file %s: %s" % (text, "repair offered" if asks else "not overruled"), rc)

# Giving up a job is a further entry of the queue actions.
done = []
queue_api.store = types.SimpleNamespace(action=lambda name, job, *_: done.append((name, job)) or "job 3 given up")
ok(send(queue_api.post_action, action="give_up", job=3)[0] == 200 and done == [("give_up", 3)], "give_up reaches the queue", done)
ok(send(queue_api.post_action, handler=foreign, action="give_up", job=3)[0] == 403 and len(done) == 1, "give_up: foreign origin refused")
ok(send(queue_api.post_action, action="finish", job=3)[0] == 400 and len(done) == 1, "an action outside the list is refused")
sys.exit(bool(tkit.failures()))
