"""The four example plugins of the older kit (task_progress, master_notes, fast_handover, host_telemetry), copied unchanged into a project of
this kit, give the same exit codes, outputs and state files as in a project of the older kit. `plugins` and `plugins --check` of this kit add
`NOTE` lines that name the uses of the old master.py; those lines are dropped before the comparison and checked on their own.

    SMK_OLD_KIT=<checkout root or kit folder of an older kit> python3 -I tests/integration/check_old_plugins.py
"""
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)
import check_project_layouts as L  # noqa: E402
from itlib import wrap as _wrap  # noqa: E402

PLUGINS = ("task_progress", "master_notes", "fast_handover", "host_telemetry")
STEPS = [("master", c, None) for c in (
	["plugins"], ["plugins", "--check"], ["help", "improvements"], ["claim", "harness"], ["status"],
	["t-add", "--title", "T one", "first task"], ["t-est", "1", "--est", "30m"], ["t-progress", "1", "doing: step"], ["t-progress"], ["t-reg"],
	["task-loop-check"], ["q-request", "--title", "Q one", "a request"], ["q-requests"], ["q-requests", "--all"], ["improvements", "list"],
	["host-telemetry", "status"], ["t-list"], ["status"], ["inbox"])]
NOTE_LINE = re.compile(r"(?m)^NOTE     .*\n")
VARIABLE = [(re.compile(r"[0-9.]+ [GM]iB free / [0-9.]+ [GM]iB"), "<disk>"),	# free disk space, installation ids and process tokens differ per run
            (re.compile(r"(?m)^((?:Host uptime|Observer process uptime \(diagnostic\)|Provider process uptime|Age since latest master claim|CPU snapshot|Memory snapshot): )\d+(?:\.\d+)?(?= \()"), r"\1<sample>"),
            (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"), "<uuid>")]
BINARY = (".sqlite3", ".db", ".lease")	# files that hold times, ids or pids


def _old_plugins_dir(old):
	"""The folder of the example plugins of the older kit."""
	for rel in ("examples/plugins", os.path.join("..", "examples", "plugins")):
		d = os.path.abspath(os.path.join(old, rel))
		if os.path.isdir(d):
			return d
	raise AssertionError("no examples/plugins next to " + old)


def _compare(old_root, say=print):
	"""Run STEPS with the plugins in the older kit and in this kit; return the number of differences."""
	old_kit = L.kit_folder(old_root)
	src = _old_plugins_dir(old_kit)
	saved = L.STEPS, L.fixture, L.env_for, L.norm, L.tree
	real_fixture, real_env, real_norm, real_tree = saved[1], saved[2], saved[3], saved[4]

	def fixture(name, base, kit_src, kind):
		"""The layout of check_project_layouts plus the unchanged plugin files."""
		proj, extras, kit = real_fixture(name, base, kit_src, kind)
		os.makedirs(os.path.join(kit, "plugins"), exist_ok=True)
		for p in PLUGINS:
			shutil.copy(os.path.join(src, p + ".py"), os.path.join(kit, "plugins", p + ".py"))
		return proj, extras, kit

	def env_for(base, extras):
		"""The usual clean environment, with plugins switched on and no background loop."""
		env = real_env(base, extras)
		env.pop("MASTER_NO_PLUGINS", None)
		env["SESSION_MASTER_NO_TASK_LOOP"] = "1"
		return env

	def norm(text, base):
		"""The usual normalisation without the NOTE lines of `plugins`."""
		text = NOTE_LINE.sub("", text)
		for pat, repl in VARIABLE:
			text = pat.sub(repl, text)
		return real_norm(text, base)

	def tree(root, base):
		"""The state files of a folder without the binary ones."""
		return {k: v for k, v in real_tree(root, base).items() if not k.endswith(BINARY)}
	L.STEPS, L.fixture, L.env_for, L.norm, L.tree = STEPS, fixture, env_for, norm, tree
	try:
		return L.compare(old_kit, ["default"], say)
	finally:
		L.STEPS, L.fixture, L.env_for, L.norm, L.tree = saved


def _check():
	"""Old plugins in this kit: equal results, and `plugins --check` names the old uses of master.py."""
	from check_update_package import _old_root
	lines = []
	total = _compare(_old_root(), lines.append)
	assert not total, "\n".join(lines)
	return "%d steps with %d unchanged plugins of the older kit, output and state folders equal" % (len(STEPS), len(PLUGINS))


_run = _wrap(_check)
_run.time_limit = 600
CHECKS = [("old_plugins", _run)]


def main():
	"""Command line: SMK_OLD_KIT names the older kit. Returns the number of differences."""
	old = os.environ.get("SMK_OLD_KIT")
	if not old:
		print("SKIP check_old_plugins: SMK_OLD_KIT is not set")
		return 0
	total = _compare(old)
	print("%s total differences: %d (%d steps, %d plugins)" % ("PASS" if not total else "FAIL", total, len(STEPS), len(PLUGINS)))
	return total


if __name__ == "__main__":
	sys.exit(1 if main() else 0)
