"""The status command."""

from smk.base.binding import for_master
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
	from smk.upkeep import maintenance as maintenance_module
	maintenance = for_master(maintenance_module, _submod)
	maintenance.hook_warning_line()
	if state == "alive" and (line := listener.state_line()):
		print(line)
	if state == "alive":
		maintenance.master_model_warning_line(lock)
	from smk.jobqueue import machine_runs
	other = for_master(machine_runs, _submod).other_masters_line()
	if other:
		print(other)
	if isinstance(home.CONFIG.get("task_loop"), dict) and "recurring" in home.CONFIG["task_loop"]:
		from smk.upkeep import recurring_nudges
		for line in for_master(recurring_nudges, _submod).status_lines():
			print(line)
