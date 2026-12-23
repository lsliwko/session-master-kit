"""Agents end only processes they started, by id (smk/hooks/end_by_name.py): commands, here-documents and scripts that end them by name are
refused, a text that only mentions such a command is not. Nothing here is run. In the cases stand PK and KA for the commands that end processes
by name, and PG, PS, LF and PD for those that find ids (see NAMES)."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
tkit.load("master")	# puts the package smk of this checkout on the path
from smk.hooks import before_tool, end_by_name  # noqa: E402
from smk.session import file_locks, git_gate, home  # noqa: E402

NAMES = dict(zip(("PK", "KA"), end_by_name.BY_NAME), PG="pgrep", PS="ps", LF="lsof", PD="pidof")
COMMANDS = (	# refused
	'PK -f "^sleep 60$" -P 1', "sleep 1; PK foo", 'kill -TERM $P; wait $P; cat x; PK -f "x" -P 1', "KA Python", "a && PK x", "a | PK x", "a & PK x", "a\nPK x", "PK x &", "PK -x a >/dev/null 2>&1 || true",
	"/usr/bin/PK -9 y", "PK -l x", "KA -h x", "\\PK x", "'PK' x", "nice -n 20 PK q", "sudo -u me PK q", "env A=1 PK q", "A=1 PK q", "timeout 5 PK q", "nohup PK q &", "exec PK q", "command PK q", "( PK a )", "{ PK a; }",
	"if true; then PK x; fi", "for i in 1 2; do PK x$i; done", "while :; do PK x; done", "f() { PK x; }; f", "case $1 in stop) PK x;; esac", "! PK x", "echo $(PK x)", "echo \"`PK x`\"", "x=$(PK x)",
	"sh -c 'PK x'", "bash -lc \"cd a; PK x\"", "eval 'PK x'", "trap 'PK x' EXIT", "ssh -p 22 host 'PK x'", "echo x | xargs PK", "xargs -n1 PK < f", "find . -name x -exec PK {} \\;", "C=PK; $C x",
	"kill $(PG -f server)", "kill -9 `PG x`", "kill \"$(PS ax | grep x | awk '{print $1}')\"", "PG -f x | xargs kill -9", "PS ax | grep y | awk '{print $1}' | xargs -I{} kill {}", "PG x | while read p; do kill $p; done",
	"for p in $(PG x); do kill $p; done", "P=$(PG x | head -1); [ -n \"$P\" ] && kill $P", "while read p; do kill $p; done < <(PS ax)", "kill $(LF -ti :80)", "kill $(PD x)", "sudo kill $(PG x)", "/bin/kill $(PG x)",
	"bash <<E\nPK x\nE", "cat <<E | sh\nPK x\nE", "echo 'PK x' | sh", "cat > r.sh <<'E'\necho a\nPK -f \"sleep 41\"\nE\nzsh r.sh", "tee r.sh <<E\nPK x\nE", "echo 'PK x' >> bin/r.command", "cat <<E | tee -a r.bash\nPK x\nE",
	"cat > run <<E\n#!/bin/sh\nPK x\nE", "cat > r.py <<E\nos.system('PK x')\nE", "cat > r.sh <<E\nkill $(PG x)\nE",
	"python3 -c \"import os; os.system('PK -f z')\"", "python3 - <<E\nsubprocess.run([\"PK\", \"-f\", \"x\"])\nE", "python3 - <<E\nsubprocess.run(('/usr/bin/KA', name))\nE", "python3 -c 'c = [\"PK\", \"-f\", x]'",
	"python3 -c 'os.execvp(\"PK\", a)'", "python3 <<E\nsubprocess.run(\"kill $(PG x)\", shell=True)\nE", "python3 <<E\nsubprocess.check_call('''cd a\nKA x''', shell=True)\nE", "python3 -c 'os.popen(\"echo \\\"a\\\"; PK x\")'",
	"PG -f server |\n  xargs kill -9", "bash -o pipefail <<E\nPK x\nE", "bash -s a <<E\nPK x\nE", "source /dev/stdin <<E\nPK x\nE", "cat <<E\nbody $(PK x)\nE", "echo \"${X:-$(PK x)}\"", "timeout --signal KILL 5 PK x", "nice --adjustment 5 PK x", "xargs --max-args 1 PK < f",
	"env -S 'PK x'", "flock l PK x", "watch 'PK x'", "su -c 'PK x'", "parallel PK ::: x", "PK x\ncat <<a=(",
	"cat > r <<E\nPK x\nE\nsh r", "cat > /tmp/r.txt <<E\nPK x\nE\nbash /tmp/r.txt", "cat > r <<E\nsleep 1\nPK -f x\nE\nchmod +x r; ./r", "cat > r <<E\nPK x\nE\nchmod 755 r", "printf 'PK x' > r; sh r", "echo 'os.system(\"PK x\")' > r.txt; python3 r.txt",
	"python3 - <<E\nsubprocess.run(['bash','-c','PK -f x'])\nE", "python3 - <<E\nsubprocess.run(['bash','-c','kill $(PG -f x)'])\nE", "python3 - <<E\nsubprocess.run(['sudo','PK','-f','x'])\nE", "python3 - <<E\nsubprocess.run(args=['PK', name])\nE",
	"python3 - <<E\ncmd = ['PK', name]\nsubprocess.run(cmd)\nE", "python3 - <<E\nif 1:\n  cmd = ['nice', 'PK'] + names\n  subprocess.Popen(cmd)\nE", "python3 -c 'os.execlp(\"PK\", \"PK\", name)'", "python3 - <<E\nsubprocess.run(f'PK {name}', shell=True)\nE",
	"perl -e 'system(\"PK x\")'", "awk 'BEGIN{system(\"PK x\")}'",
	"python3 -c 'run([\"taskkill\", \"/F\", \"/IM\", \"a.exe\"])'", "taskkill /F /IM a.exe", "taskkill.exe //im a.exe", "taskkill -fi 'x eq y'", "Stop-Process -Name a", "Get-Process a | Stop-Process",
	"kill $(tasklist)", "Stop-Process -ProcessName a")
TEXTS = (	# allowed
	"PG -fl sleep", "kill $P", "kill -TERM 123", "P=$!; sleep 1; kill $P", "sleep 9 & P=$!; PS -p $P; kill \"$P\"", "kill -0 $(PG x)", "kill -l $(PS x)", "kill $(cat x.pid)", "jobs -p | xargs kill", "PS ax | grep x; kill $P", "PG x; xargs kill < own.txt",
	'grep -n "PK" -r .', "grep PK x", 'echo "never PK by name"', "echo never PK x", "PS -Ao pid,command | grep python", "man PK | head", 'rg "PK|KA" docs', "git log --grep=PK", "sed -n 1,5p PK-notes.md", "nice -n 5 grep PK x",
	"s = 'NEVER end processes by pattern (PK, KA or with PG)'", "rule: never use PK, KA.", "git commit -m 'fix: stop; PK x is gone'", "master.py post a \"do not use it; PK -f x\nPK y\nkill $PIDS\"", "PK --help", "KA -l", "PK", "command -v PK", "which PK",
	"cat > notes.md <<E\nPK and KA are refused\nPK x\nE", "cat <<E\nPK x\nE", "cat > notes <<E\nPK x\nE", "echo 'PK x' > a.txt", "tee a.md <<E\nPK x\nE", "# PK x", "ls # ; PK x", "cat > r.sh <<E\n# PK x\necho 'PK x'\nE", "cat r.sh PK x",
	"python3 - <<E\n'''PK x'''\nprint('PK x')\nnames = ['PK', 'KA']\nE", "cat > r.py <<E\n# os.kill, not PK x\ntext = 'PK x'\nE", "PKx y", "my-PK x", "./PK.sh x", "PK=1", "X=PK", "names=(PK KA)", "kill $(tail -1 pids)", "python3 a.py PK x",
	"cat > r <<E\nPK x\nE\ncat r", "cat > r <<E\nPK x\nE\nchmod 644 r", "cat <<'E'\nbody $(PK x)\nE", "echo 'PK x' > r; sh q", "python3 - <<E\nnames = ['PK', 'KA']\nprint(names)\nsubprocess.run(['grep', '-c', 'PK', path])\nE",
	"python3 - <<E\nsubprocess.run(['echo', 'PK x'])\nos.kill(pid, 9)\nE", "PG x |\n  xargs echo", "echo a > pipe", "echo a | tee pipe",
	"taskkill /F /PID 12", "echo taskkill /IM x", "Stop-Process -Id 5", "find . -name PK")


def named(text):
	"""TEXT with the real names of the commands."""
	return re.sub("|".join(NAMES), lambda m: NAMES[m[0]], text)


class EndByName(unittest.TestCase):
	"""The rule in the PreToolUse hook of an agent."""

	def setUp(self):
		"""One project without added ones, no agent variables and no file claims."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = str(Path(tmp.name).resolve())
		os.mkdir(os.path.join(self.root, "docs"))
		for patch in (mock.patch.dict(os.environ), mock.patch.object(file_locks, "read_file_locks", return_value={}), mock.patch.object(home, "PROJECTS", None),
		              mock.patch.object(home, "PROJECT", self.root), mock.patch.object(home, "REPO", self.root), mock.patch.object(home, "CONFIG", {"write_folders": ["*"]})):
			patch.start()
			self.addCleanup(patch.stop)
		for name in git_gate.AGENT_ENV:
			os.environ.pop(name, None)

	def refused(self, tool, agent="a", **inputs):
		"""True when the hook refuses the call of TOOL because of this rule."""
		reason = before_tool._tool_restriction(dict(tool_name=tool, tool_input=inputs, cwd=self.root, session_id="s", **({"agent_id": agent} if agent else {})), None) or ""
		self.assertIn(reason, ("", "BLOCKED (agent): " + end_by_name.REASON), inputs)
		return bool(reason)

	def test_commands(self):
		"""Every form of ending processes by name is refused to an agent, every text about it is allowed."""
		for texts, expected in ((COMMANDS, True), (TEXTS, False)):
			for text in texts:
				self.assertEqual(self.refused("Bash", command=named(text)), expected, text)

	def test_not_for_sessions_and_off(self):
		"""The rule is for agents, also for those known by a variable only, and a setting switches it off."""
		text = named("PK x")
		self.assertFalse(self.refused("Bash", agent=None, command=text))
		self.assertFalse(self.refused("Write", agent=None, file_path="a.sh", content=text))
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="job"):
			self.assertTrue(self.refused("Bash", agent=None, command=text))
		for value, expected in ((False, False), (True, True), (None, True)):
			with mock.patch.dict(home.CONFIG, end_by_name_check=value):
				self.assertEqual(self.refused("Bash", command=text), expected, value)
				self.assertEqual(self.refused("Write", file_path="a.sh", content=text), expected, value)

	def test_written_scripts(self):
		"""Shell and Python scripts, by extension or first line, also a part of one; other files hold any text."""
		text, code, call = named("a\nPK x\n"), named("import os\nos.system('PK x')\n"), named("run(['PK', '-f', 'x'])\n")
		for path, content, expected in (
				("a.sh", text, True), ("b/a.ZSH", text, True), ("a.command", text, True), ("a.cmd", named("taskkill /IM x"), True), ("a.ps1", named("Stop-Process -Name x"), True), ("a.py", code, True), ("a.py", call, True), ("a.bat", named("taskkill /IM x"), True), ("a.PY", code, True),
				("a.py", text, False), ("a.sh", code, False), ("a.md", text, False), ("a.txt", "#!/bin/sh\n" + text, False), ("tool", "#!/bin/sh\n" + text, True), ("tool", text, False), ("tool", "#!/usr/bin/env python3\n" + call, True),
				("tool", "#!/usr/bin/env python3\n" + text, False), ("a.sh", named("# PK x\necho 'PK x'\n"), False)):
			self.assertEqual(self.refused("Write", file_path=path, content=content), expected, (path, content))
		for name, first in (("script", "#!/bin/bash\n"), ("words", "text\n")):
			Path(self.root, name).write_text(first)
			self.assertEqual(self.refused("Edit", file_path=name, old_string="", new_string=text), name == "script", name)
			self.assertEqual(self.refused("Edit", file_path=os.path.join(self.root, name), old_string="", new_string=text), name == "script", name)
		self.assertTrue(self.refused("Edit", file_path="a.sh", old_string="b", new_string="it's\n" + text))
		self.assertFalse(self.refused("Edit", file_path="a.sh", old_string=text, new_string="b"))
		self.assertTrue(self.refused("MultiEdit", file_path="a.sh", edits=[{"old_string": "b", "new_string": "c"}, {"old_string": "d", "new_string": text}]))
		self.assertFalse(self.refused("MultiEdit", file_path="a.md", edits=[{"old_string": "b", "new_string": text}]))
		self.assertFalse(self.refused("Read", file_path="a.sh"))

	def test_patches(self):
		"""The added lines of a patch, per file."""
		patch = "*** Begin Patch\n*** Update File: %s\n@@\n%sPK x\n*** Add File: b.md\n+PK y\n*** End Patch\n"
		for tool in ("apply_patch", "Edit"):	# a host's patch tool can arrive under the name Edit
			for name, sign, expected in (("a.sh", "+", True), ("a.sh", "-", False), ("a.sh", " ", False), ("a.md", "+", False)):
				self.assertEqual(self.refused(tool, command=named(patch % (name, sign))), expected, (tool, name, sign))

	def test_shipped_configuration(self):
		"""The configuration that comes with the kit has the check on."""
		text = Path(__file__).resolve().parents[2].joinpath("session-master-config.json").read_text(encoding="utf-8")
		self.assertEqual(re.findall(r"^\s*end_by_name_check: *(\w+)", text, re.M), ["true"])

	def test_hook_process(self):
		"""The hook of an installed kit refuses the command and names the way out."""
		project = tkit.temp_project()
		kit = Path(tkit.copy_kit(os.path.join(project.proj, "session-master-kit")))
		calls = [("true; PK x", 2)]
		if hasattr(os, "mkfifo"):	# a pipe that nobody reads, and on Linux an output of the hook, would keep it waiting
			os.mkfifo(os.path.join(project.proj, "pipe"))
			calls += [("echo a > pipe; PK x", 2), ("echo a > pipe", 0), ("ls | tee /dev/stderr | wc -l", 0)]
		for command, expected in calls:
			data = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": project.proj, "session_id": "s", "agent_id": "a", "tool_input": {"command": named(command)}})
			code, _, err = tkit.run_script(kit / "master.py", "hook", env=project.env, cwd=project.proj, stdin=data, timeout=30)
			self.assertEqual(code, expected, (command, err))
			self.assertEqual("P=$!; kill" in err, bool(expected), err)


if __name__ == "__main__":
	unittest.main()
