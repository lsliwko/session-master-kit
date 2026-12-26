"""The status command."""

from smk.session import chats
from smk.session import home
from smk.session import listener
from smk.session import master_lock
from smk.session import processes
from smk.base.flat import submod as _submod


def print_chats(out=None):
	"""One line per open chat (the master's only above its sub-agents), its sub-agents below it."""
	for row in chats.live_chats():
		print(f"chat: {row['name']} [{chats.chat_facts(row)}] {'working' if row['working'] else 'idle'}"
		      + ("" if row["project_id"] == "home" else f" project {row['project_id']}") + (" (master)" if row["master"] else ""),
		      file=out)
		for agent in row["agents"]:
			print(f"  sub-agent: {agent['name']} [{chats.agent_facts(row, agent)}] {'working' if agent['working'] else 'finished'}",
			      file=out)


def status():
	"""Print who the master is, its state and the older live sessions."""
	lock = master_lock.read_lock()
	if not lock:
		print("no master lock")
		print_chats()
		return
	state = processes.owner_state(lock)
	label = {"alive": "ALIVE", "dead": "DEAD (lock void)", "unknown": "UNKNOWN (verify host access)"}[state]
	print(f"master: {master_lock.lock_label(lock)} pid {lock.get('pid')} since {lock.get('since')} {label} fence #{lock.get('fence_token', 0)}")
	for p in lock.get("previous", []):
		print(f"older: {master_lock.lock_label(p)} pid {p['pid']} {processes.owner_state(p)}")
	me = processes.session_pid()
	verified = state == "alive" and me == lock.get("pid") and not master_lock.owner_mismatch(lock, me)
	print(f"this session pid {me}: {'MASTER' if verified else 'not master'}")
	print_chats()
	_submod("maintenance").hook_warning_line()
	if state == "alive" and listener.state_line():
		print(listener.state_line())
	if state == "alive":
		_submod("maintenance").master_model_warning_line(lock)
	other = _submod("machine_runs").other_masters_line()
	if other:
		print(other)
	if isinstance(home.CONFIG.get("task_loop"), dict) and "recurring" in home.CONFIG["task_loop"]:
		for line in _submod("recurring_nudges").status_lines():
			print(line)
