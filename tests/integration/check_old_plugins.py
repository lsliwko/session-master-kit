"""The example plugins of the older kit (those of PLUGINS which it has), copied unchanged into a project of this kit, give the same exit codes, outputs and state files as in a project of the older kit. `plugins` and `plugins --check` of this kit add
`NOTE` lines that name the uses of the old master.py; those lines are dropped before the comparison and checked on their own.

    SMK_OLD_KIT=<checkout root or kit folder of an older kit> python3 -I tests/integration/check_old_plugins.py

Without SMK_OLD_KIT the check prints SKIP.
"""
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)
import check_project_layouts as L  # noqa: E402
from check_old_kit_commands import EXTRA_NORM  # noqa: E402
from itlib import wrap as _wrap  # noqa: E402

PLUGINS = ("task_progress", "master_notes", "fast_handover", "host_telemetry")
STEPS = [("master", c, None) for c in (
	["plugins"], ["plugins", "--check"], ["help", "improvements"], ["claim", "harness"], ["status"],
	["t-add", "--title", "T one", "first task"], ["t-est", "1", "--est", "30m"], ["t-progress", "1", "doing: step"], ["t-progress"], ["t-reg"],
	["task-loop-check"], ["q-request", "--title", "Q one", "a request"], ["q-requests"], ["q-requests", "--all"], ["improvements", "list"],
	["host-telemetry", "status"], ["t-list"], ["status"], ["inbox"])]
FORWARDED = "uses names of the old master.py, answered by the compatibility layer: "
NOTES_119 = [
	"NOTE     fast_handover: " + FORWARDED + "claim, inbox, procs_list, status_all",
	"NOTE     task_progress: " + FORWARDED + "ANSWER_REMINDER_REPEAT_SECONDS, CONFIG, GUARD, INBOX, P, PC, _owner_mismatch, config_paths (+13 more)",
]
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
	present = [p for p in PLUGINS if os.path.isfile(os.path.join(src, p + ".py"))]
	assert present, "none of the plugins %s in %s" % (", ".join(PLUGINS), src)
	with open(os.path.join(old_kit, "VERSION"), encoding="ascii") as f:
		flat_plugins = f.read().strip() == "11.9.0"
	saved = L.STEPS, L.fixture, L.env_for, L.norm, L.tree, L.run_layout
	real_fixture, real_env, real_norm, real_tree, real_layout = saved[1:]

	def run_layout(kind, kit_src, base):
		"""Verify both reports before removing the two known forwarding notices for the flat plugins."""
		results, trees = real_layout(kind, kit_src, base)
		if flat_plugins and kit_src == L.NEW_KIT:
			for i, (label, rc, out, err) in enumerate(results):
				if label not in ("master plugins", "master plugins --check"):
					continue
				lines = out.splitlines(keepends=True)
				notes = [line.rstrip("\n") for line in lines if line.startswith("NOTE ")]
				assert notes == NOTES_119, "%s: expected %r, got %r" % (label, NOTES_119, notes)
				results[i] = (label, rc, "".join(line for line in lines if line.rstrip("\n") not in NOTES_119), err)
		return results, trees

	def fixture(name, base, kit_src, kind):
		"""The layout of check_project_layouts plus the unchanged plugin files."""
		proj, extras, kit = real_fixture(name, base, kit_src, kind)
		os.makedirs(os.path.join(kit, "plugins"), exist_ok=True)
		for p in present:
			shutil.copy(os.path.join(src, p + ".py"), os.path.join(kit, "plugins", p + ".py"))
		return proj, extras, kit

	def env_for(base, extras):
		"""The usual clean environment, with plugins switched on and no background loop."""
		env = real_env(base, extras)
		env.pop("MASTER_NO_PLUGINS", None)
		env["SESSION_MASTER_NO_TASK_LOOP"] = "1"
		return env

	def norm(text, base):
		"""Normalise variable system readings and installation identifiers."""
		for pat, repl in VARIABLE + EXTRA_NORM:
			text = pat.sub(repl, text)
		return real_norm(text, base)

	def tree(root, base):
		"""The state files of a folder without the binary ones."""
		return {k: v for k, v in real_tree(root, base).items() if not k.endswith(BINARY)}
	L.STEPS, L.fixture, L.env_for, L.norm, L.tree, L.run_layout = STEPS, fixture, env_for, norm, tree, run_layout
	try:
		return L.compare(old_kit, ["default"], say)
	finally:
		L.STEPS, L.fixture, L.env_for, L.norm, L.tree, L.run_layout = saved


def _check():
	"""Old plugins in this kit: equal results, and `plugins --check` names the old uses of master.py."""
	lines = []
	total = _compare(L.older_kit(), lines.append)
	assert not total, "\n".join(lines)
	return "%d steps with the unchanged plugins of the older kit, output and state folders equal" % len(STEPS)


_run = _wrap(_check)
_run.time_limit = 3000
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
