"""Kit code imports only the standard library and its own modules, and starts only the listed programs."""
import ast
import functools
import gc
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import itlib  # noqa: E402

KIT = tkit.kit_dir()
# names under which the kit loads files of its own
ALIASES = {"provider_base", "smk_kit_loader", "smk_platform_compat", "smk_scan_worker"}
ALLOWED = {
	"ps", "lsof", "tasklist", "taskkill", "caffeinate", "systemd-inhibit", "bash", "sh",	# named by the rule
	"python", "python3", "py", "python3.%d",	# the interpreter itself
	"claude", "agy", "antigravity", "codex", "gh",	# command lines of the supported AI providers
	# supplied by one of the systems, used where Python has no call for it
	"launchctl", "open", "sysctl", "taskpolicy", "xdg-open", "netstat", "ionice", "nice", "systemd-run", "attrib",
	"tmutil", "mdfind", "updatedb", "tracker", "tracker3", "balooctl", "balooctl6",	# file indexers, each optional
	"winget", "brew",	# the system's package manager, only when the user presses Install on a missing tool
	"ssh",	# the shared queue on another machine of the user
}
OPTIONAL_STARTS = {("smk/dashboard/compression_notice.py", "btrfs")}	# the optional compression probe and Apply
GIT_MODULES = {"git_guard.py", "smk/session/git_commit.py", "tools/plugins/project_checks.py"}
HOOK_SCRIPTS = ("hook.sh", "hook.cmd")	# may start curl: optional, they fall back to hook_client.py without it
SHELL_EXCEPTIONS = {(script, "curl") for script in HOOK_SCRIPTS}
FOREIGN = {"curl", "wget", "node", "npm", "npx", "docker", "podman", "pip", "pip3", "powershell", "pwsh", "osascript", "wmic", "jq", "rg",
           "rsync", "perl", "ruby"}
STARTERS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput", "system", "popen", "startfile",
            "execv", "execvp", "execve", "execvpe", "execl", "execlp", "spawnv", "spawnl", "posix_spawn", "posix_spawnp", "create_subprocess_exec"}
RUNNERS = {"subprocess", "_subprocess", "os", "asyncio"}
# a file without one of these words starts nothing, so its tree is not searched (the names of STARTERS and FOREIGN)
MAY_START = re.compile(r"subprocess|asyncio|which|popen|system|startfile|exec[vl]|spawn|\b(?:%s)\b" % "|".join(sorted(FOREIGN | {"git"})))
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


@functools.cache
def sources(root):
	"""(path below ROOT with /, text, all nodes of the syntax tree) of every Python file, parsed once."""
	found = []
	gc.disable()	# the trees hold no cycles; collecting while they are built doubles the time
	for folder, _, names in os.walk(root):
		for name in sorted(names):
			if name.endswith(".py"):
				path = os.path.join(folder, name)
				with open(path, encoding="utf-8") as stream:
					text = stream.read()
				found.append((os.path.relpath(path, root).replace(os.sep, "/"), text, tuple(ast.walk(ast.parse(text)))))
	gc.enable()
	return tuple(found)


def own_names(root):
	"""Top names of the modules and packages of the kit folder ROOT."""
	names = set()
	for folder in ("", "providers", "tools"):
		path = os.path.join(root, folder)
		if os.path.isdir(path):
			names.update(n[:-3] if n.endswith(".py") else n for n in os.listdir(path)
			             if n.endswith(".py") or os.path.isdir(os.path.join(path, n)))
	return names


def foreign_imports(root):
	"""Every import that is neither of the standard library nor of the kit."""
	known = set(sys.stdlib_module_names) | own_names(root) | ALIASES
	found = []
	for rel, _, nodes in sources(root):
		for node in nodes:
			if isinstance(node, ast.Import):
				names = [a.name for a in node.names]
			elif isinstance(node, ast.ImportFrom) and not node.level:
				names = [node.module]
			elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__")
			      and node.args and isinstance(node.args[0], ast.Constant)):
				names = [node.args[0].value]
			else:
				continue
			found += ["%s:%d %s" % (rel, node.lineno, n) for n in names if n.split(".")[0] not in known]
	return found


def _own_nodes(scope):
	"""The nodes of SCOPE without those of the functions inside it."""
	todo = list(ast.iter_child_nodes(scope))
	while todo:
		node = todo.pop()
		yield node
		if not isinstance(node, SCOPES):
			todo.extend(ast.iter_child_nodes(node))


def _values(scope):
	"""{name: expressions assigned to it} of SCOPE."""
	values = {}
	for node in _own_nodes(scope):
		if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
			for target in getattr(node, "targets", None) or [node.target]:
				if isinstance(target, ast.Name):
					values.setdefault(target.id, []).append(node.value)
		elif isinstance(node, (ast.For, ast.comprehension)) and isinstance(node.target, ast.Name) and isinstance(node.iter, (ast.Tuple, ast.List)):
			values.setdefault(node.target.id, []).extend(node.iter.elts)
	return values


def _heads(node, values, depth=0):
	"""The literal program names that the expression NODE can start with."""
	if depth > 4:
		return []
	if isinstance(node, ast.Constant):
		return [node.value] if isinstance(node.value, str) else []
	if isinstance(node, (ast.List, ast.Tuple)):
		return _heads(node.elts[0], values, depth + 1) if node.elts else []
	if isinstance(node, ast.BinOp):
		return _heads(node.left, values, depth + 1)
	if isinstance(node, ast.IfExp):
		return _heads(node.body, values, depth + 1) + _heads(node.orelse, values, depth + 1)
	if isinstance(node, ast.Name):
		return [h for v in values.get(node.id, []) for h in _heads(v, values, depth + 1)]
	return []


def program(text):
	"""The program name of the first word TEXT of a command."""
	name = text.replace("\\", "/").rstrip("/").split("/")[-1].lower()
	return name[:-4] if name.endswith((".exe", ".cmd")) else name


def started(nodes):
	"""(line, program) of every literal program that the module of NODES (its tree first) starts or looks up."""
	tree = nodes[0]
	module = _values(tree)
	runners, direct = set(RUNNERS), {}	# also under the names an import gives them
	for node in nodes:
		if isinstance(node, ast.Import):
			runners.update(a.asname for a in node.names if a.asname and a.name in RUNNERS)
		elif isinstance(node, ast.ImportFrom) and node.module in RUNNERS:
			direct.update((a.asname or a.name, a.name) for a in node.names if a.name in STARTERS)
	for scope in [tree] + [n for n in nodes if isinstance(n, SCOPES)]:
		values = dict(module, **_values(scope))
		for node in _own_nodes(scope):
			args = isinstance(node, ast.Call) and (node.args or [k.value for k in node.keywords if k.arg in ("args", "cmd", "path", "command", "file")])
			if args:
				func = node.func
				name = getattr(func, "attr", getattr(func, "id", ""))
				base = ast.unparse(func.value).split(".")[0] if isinstance(func, ast.Attribute) else ""
				own = isinstance(func, ast.Name) and name in direct
				name = direct[name] if own else name
				if name == "which" or own or name in STARTERS and base in runners:
					arg = args[1] if name.startswith("spawn") and len(args) > 1 else args[0]
					for head in _heads(arg, values):
						words = head.split() if name in ("system", "popen", "getoutput", "getstatusoutput") else [head]
						if words and words[0]:
							yield node.lineno, program(words[0])
			# a foreign program in an argument list counts wherever the list is built
			if (isinstance(node, ast.List) and len(node.elts) > 1 and isinstance(node.elts[0], ast.Constant)
			    and isinstance(node.elts[0].value, str) and program(node.elts[0].value) in FOREIGN):
				yield node.lineno, program(node.elts[0].value)


@functools.cache
def starts(root):
	"""(path, line, program) of every start of the kit folder ROOT."""
	return tuple((rel, line, name) for rel, text, nodes in sources(root) if MAY_START.search(text) for line, name in started(nodes))


def unlisted(root):
	"""Every start of a program that is not listed; git is left to git_outside."""
	return sorted({"%s:%d %s" % (rel, line, name) for rel, line, name in starts(root)
	               if name != "git" and name not in ALLOWED and (rel, name) not in OPTIONAL_STARTS})


def git_outside(root):
	"""Every start of git outside the git modules."""
	return sorted({"%s:%d" % (rel, line) for rel, line, name in starts(root) if name == "git" and rel not in GIT_MODULES})


def shell_foreign(paths):
	"""Lines of the shell scripts PATHS that start a foreign program or git."""
	word = re.compile(r"""(?:^\s*@?|[;&|(]\s*|\$\(\s*)["']?(?:[^\s"';&|()=]*[\\/])?(%s)(?:\.exe)?(?=["']?(?:\s|$))""" % "|".join(sorted(FOREIGN | {"git"})), re.I)
	comment = re.compile(r"\s*(?:#|::|@?rem\b)", re.I)
	found = []
	for path in paths:
		with open(path, encoding="utf-8") as stream:
			found += ["%s:%d %s" % (os.path.basename(path), n, m[1].lower()) for n, line in enumerate(stream, 1)
			          if not comment.match(line) and (m := word.search(line))
			          and (os.path.basename(path), m[1].lower()) not in SHELL_EXCEPTIONS]
	return found


def plant(files):
	"""A temporary folder with FILES {name: text}."""
	folder = tempfile.TemporaryDirectory()
	for name, text in files.items():
		with open(os.path.join(folder.name, name), "w", encoding="utf-8") as stream:
			stream.write(text)
	return folder


class Programs(unittest.TestCase):
	def test_imports_are_standard_library_or_kit(self):
		self.assertEqual(foreign_imports(KIT), [], "standard library only")

	def test_only_listed_programs_are_started(self):
		self.assertEqual(unlisted(KIT), [], "use Python or a listed program")

	def test_git_only_in_the_git_modules(self):
		self.assertEqual(git_outside(KIT), [], "git belongs into %s" % ", ".join(sorted(GIT_MODULES)))

	def test_shell_files_start_no_foreign_program(self):
		paths = [os.path.join(KIT, n) for n in os.listdir(KIT) if n.endswith((".sh", ".cmd", ".bat"))]
		paths += [os.path.join(tkit.ROOT, "tests", "test-kit.sh"), os.path.join(tkit.ROOT, "tests", "default", "test-kit.sh")]
		self.assertEqual(shell_foreign(paths), [], "no other installed program")

	# breach: 10c
	def test_a_planted_foreign_import_and_program_are_found(self):
		with plant({"a.py": "import requests\nimport subprocess\ncmd = ['curl', '-s']\nsubprocess.run(cmd)\n"
		                    "def f():\n    subprocess.run(['git', 'log'])\n    subprocess.call(['powershell', '-c'])\n",
		            "b.sh": "cd x && curl -s y\n"}) as folder:
			self.assertEqual(foreign_imports(folder), ["a.py:1 requests"])
			self.assertEqual(unlisted(folder), ["a.py:3 curl", "a.py:4 curl", "a.py:7 powershell"])
			self.assertEqual(git_outside(folder), ["a.py:6"])
			self.assertEqual(shell_foreign([os.path.join(folder, "b.sh")]), ["b.sh:1 curl"])

	# breach: 10c
	def test_other_ways_to_start_a_program_are_found(self):
		with plant({"a.py": "import os\nimport subprocess as sp\nfrom subprocess import run as go\nos.posix_spawn('/usr/bin/node', ('node',), {})\n"
		                    "sp.run(args=('curl', '-V'))\ngo(('docker', 'info'))\n",
		            "b.sh": "/usr/bin/curl x\n\"$HOME/bin/jq\" y\n", "c.cmd": "CURL.EXE -s\n"}) as folder:
			self.assertEqual(unlisted(folder), ["a.py:4 node", "a.py:5 curl", "a.py:6 docker"])
			self.assertEqual(shell_foreign([os.path.join(folder, n) for n in ("b.sh", "c.cmd")]), ["b.sh:1 curl", "b.sh:2 jq", "c.cmd:1 curl"])

	def test_only_hook_scripts_may_start_curl(self):
		with plant({"hook.sh": "curl -s y\n", "hook.cmd": "curl.exe -sS y\n", "other.sh": "curl -s y\n", "other.cmd": "curl.exe -sS y\n"}) as folder:
			paths = [os.path.join(folder, n) for n in ("hook.sh", "hook.cmd", "other.sh", "other.cmd")]
			self.assertEqual(shell_foreign(paths), ["other.sh:1 curl", "other.cmd:1 curl"])

	def test_hook_scripts_fall_back_to_the_python_client(self):
		for name in HOOK_SCRIPTS:
			with open(os.path.join(KIT, name), encoding="utf-8") as stream:
				lines = [line for line in stream if not re.match(r"\s*(?:#|::|@?rem\b)", line, re.I)]
			self.assertIn("hook_client.py", "".join(lines), name)

	@unittest.skipIf(os.name == "nt", "hook.sh needs sh")
	def test_hook_sh_works_without_curl(self):
		with tempfile.TemporaryDirectory() as box:
			kit, bare = os.path.join(box, "p", "session-master-kit"), os.path.join(box, "bin")
			shutil.copytree(KIT, kit, ignore=shutil.ignore_patterns("__pycache__", ".state", "*.json"))
			state = os.path.join(box, "state")
			os.makedirs(state)
			os.makedirs(bare)
			stamp = os.path.join(state, "server-start.stamp")	# a start was tried 10 s ago: the client starts no server
			with open(stamp, "w", encoding="ascii") as stream:
				stream.write("0\n")
			os.utime(stamp, (time.time() - 10,) * 2)
			for name in ("sh", "cat", "grep", "rm", "env", "mktemp", "head", "tail"):
				os.symlink(shutil.which(name), os.path.join(bare, name))
			os.symlink(sys.executable, os.path.join(bare, "python3"))
			env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "CLAUDE", "SMK"))}
			env.update(PATH=bare, HOME=box, TMPDIR=box, SESSION_MASTER_DIR=state)
			payload = {"session_id": "s", "cwd": os.path.join(box, "p"), "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}}
			done = subprocess.run([os.path.join(bare, "sh"), os.path.join(kit, "hook.sh"), "hook"], input=json.dumps(payload).encode(),
			                      env=env, cwd=os.path.join(box, "p"), capture_output=True, timeout=300)
			self.assertEqual(done.returncode, 0, done.stderr)
			with open(os.path.join(state, "hook-errors.log"), encoding="utf-8") as stream:
				self.assertIn("hook ran without the server", stream.read())
			self.assertFalse(os.path.exists(os.path.join(state, "server-start")), "the test starts no server")

	def test_standard_library_and_listed_programs_pass(self):
		with plant({"b.py": "import os, b\nimport subprocess\nsubprocess.run(['ps', '-A'])\nwords = ['curl']\n",
		            "b.sh": "# curl is not used\necho 'no curl here'\n"}) as folder:
			self.assertEqual(foreign_imports(folder) + unlisted(folder) + git_outside(folder), [])
			self.assertEqual(shell_foreign([os.path.join(folder, "b.sh")]), [])


def check_programs():
	"""The program lists as one check of tests/integration/run.py; it parses the whole kit and takes longer than the default pack allows."""
	result = unittest.TestResult()
	unittest.defaultTestLoader.loadTestsFromTestCase(Programs).run(result)
	bad = result.errors + result.failures
	assert not bad, bad[0][1]


CHECKS = [("programs", itlib.wrap(check_programs))]


if __name__ == "__main__":
	unittest.main()
