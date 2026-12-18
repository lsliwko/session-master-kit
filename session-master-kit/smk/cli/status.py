"""The status command."""

from smk.session import home
from smk.session import master_lock
from smk.session import processes
from smk.base.flat import submod as _submod


def status():
	"""Print who the master is, its state and the older live sessions."""
	lock = master_lock.read_lock()
	if not lock:
		print("no master lock")
		return
	state = processes.owner_state(lock)
	label = {"alive": "ALIVE", "dead": "DEAD (lock void)", "unknown": "UNKNOWN (verify host access)"}[state]
	print(f"master: {master_lock.lock_label(lock)} pid {lock.get('pid')} since {lock.get('since')} {label} fence #{lock.get('fence_token', 0)}")
	for p in lock.get("previous", []):
		print(f"older: {master_lock.lock_label(p)} pid {p['pid']} {processes.owner_state(p)}")
	me = processes.session_pid()
	verified = state == "alive" and me == lock.get("pid") and not master_lock.owner_mismatch(lock, me)
	print(f"this session pid {me}: {'MASTER' if verified else 'not master'}")
	_submod("maintenance").hook_warning_line()
	if state == "alive":
		warning = _submod("maintenance").master_model_warning(lock)
		if warning:
			print("WARNING: " + warning)
	other = _submod("machine_runs").other_masters_line()
	if other:
		print(other)
	if isinstance(home.CONFIG.get("task_loop"), dict) and "recurring" in home.CONFIG["task_loop"]:
		for line in _submod("recurring_nudges").status_lines():
			print(line)
