"""What the kit needs: every program that its code starts stands on the list ALLOWED below, and every module it imports is one of the Python
standard library or of the kit. The source is read, nothing of it runs. A new program: use the standard library instead, or add it to the
list with the reason. Optional developer harnesses: test-kit-harness-skip.py.
Usage: python3 -I test-kit-allowed-programs.py [KIT_ROOT]"""
import ast
import os
from pathlib import Path
import re
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(tkit.ROOT)
KIT = ROOT / "session-master-kit"
sys.path.insert(0, str(KIT))
from smk.session import shell_commands  # noqa: E402

BASE = "command of the operating system"
ALLOWED = {
	**dict.fromkeys(("ps", "lsof", "netstat", "nice", "sh", "bash", "ssh"), BASE),
	**dict.fromkeys(("caffeinate", "ioreg", "launchctl", "mdfind", "open", "pmset", "sysctl", "taskpolicy", "tmutil", "vm_stat"), BASE + ": macOS"),
	**dict.fromkeys(("systemd-inhibit", "systemd-run", "updatedb", "xdg-open"), BASE + ": Linux"),
	**dict.fromkeys(("balooctl", "balooctl6", "tracker", "tracker3"), BASE + ": Linux, the file search of the desktop"),
	**dict.fromkeys(("attrib", "taskkill"), BASE + ": Windows"),
	**dict.fromkeys(("python", "python3", "py"), "the Python that runs the kit"),
	**dict.fromkeys(("agy", "antigravity", "claude", "codex", "copilot", "kimi"), "the command line of a supported provider"),
}
OPTIONAL = {	# program: the only files that may start it; each works without it
	"gh": ("smk/session/git_commit.py",),	# reads whether a repository is archived, works without gh
	"git": ("git_guard.py", "smk/session/git_commit.py", "smk/session/git_repos.py", "tools/plugins/project_checks.py"),	# the read-only guard, the commit command and the checks that the user switches on
	"btrfs": ("smk/dashboard/compression_notice.py",),	# read a compression property and set it after Apply
	**dict.fromkeys(("brew", "winget"), ("smk/dashboard/tool_notice.py",)),	# an install button, pressed by the user
}
STARTS = re.compile(r"(?:\w*subprocess\.(?:run|Popen|call|check_call|check_output|getoutput|getstatusoutput)|os\.(?:system|popen|exec\w+|spawn\w+|posix_spawnp?)"
                    r"|shutil\.which|(?:\w+\.)*(?:run|which|output|ask|_run|run_capture|run_shell_capture))$")
SYSTEM = re.compile(r"(?:\w*subprocess|os|shutil)\.")	# calls of the library, no functions of the kit
NAME = re.compile(r"(?:[A-Za-z]:)?[\w./\\+][\w./\\+-]*")
SUBCOMMANDS = {"exec", "index", "install", "listen", "post", "self-compact"}	# first words of lists that a program is put in front of
SHELL_WORDS = {	# what a script may use besides ALLOWED: builtins of the shell and base commands
	*"[ [[ : . break pwd case cd command continue echo eval exec exit export local printf read return set shift source test trap true false type umask unset wait kill".split(),
	*"awk basename cat chmod cmp cp cut date dirname env find grep head id ls mkdir mktemp mv rm rmdir sed sleep sort stat tail tee touch tr uname uniq wc xargs".split(),
}
IN_SCRIPTS = {"curl": ("hook.sh",)}	# a faster way in the hook scripts; without it they call Python


def dotted(node):
	"""The name `a.b.c` of the expression NODE, "" for another one."""
	names = []
	while isinstance(node, ast.Attribute):
		names.append(node.attr)
		node = node.value
	return ".".join([node.id, *reversed(names)]) if isinstance(node, ast.Name) else ".".join(["x", *reversed(names)]) if names else ""


def constants(node):
	"""The texts which the expression NODE can be: its own, or each of a list or a choice."""
	if isinstance(node, ast.Constant):
		return [node.value] if isinstance(node.value, str) else []
	if isinstance(node, ast.IfExp):
		return constants(node.body) + constants(node.orelse)
	if isinstance(node, ast.BoolOp):
		return [text for value in node.values for text in constants(value)]
	return []


def parts(node):
	return [text for item in node.elts for text in constants(item)] if isinstance(node, (ast.List, ast.Tuple, ast.Set)) else constants(node)


def first_word(node):
	"""The expression that names the program of the command NODE."""
	while True:
		if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
			node = node.elts[0]
		elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
			node = node.left
		else:
			return node


KINDS = (ast.Assign, ast.Call, ast.Constant, ast.For, ast.Import, ast.ImportFrom, ast.List, ast.comprehension)


def nodes_of(source):
	"""The nodes of the Python text SOURCE that programs() and modules() look at, or SOURCE itself when it is such a list."""
	return [node for node in ast.walk(ast.parse(source)) if isinstance(node, KINDS)] if isinstance(source, str) else source


def programs(source):
	"""{program: line} of what the Python SOURCE (text or nodes_of it) starts: the first word of the argument of a call that starts or looks for a program, also when
	a variable of that name holds it, and of every list that looks like a command line. Python text inside a text counts too."""
	nodes, found, values = nodes_of(source), {}, {}
	for node in nodes:
		pairs = [(node.target, node.iter)] if isinstance(node, (ast.For, ast.comprehension)) else [(t, node.value) for t in node.targets] if isinstance(node, ast.Assign) else []
		for target, value in pairs:
			if isinstance(target, ast.Name):
				values.setdefault(target.id, []).extend(parts(value) if isinstance(node, (ast.For, ast.comprehension)) else constants(first_word(value)))

	def add(texts, line):
		for text in texts:
			word = text.split()[0] if text.split() else ""
			if NAME.fullmatch(word):
				found.setdefault(re.sub(r"(?i)\.(exe|cmd|bat)$", "", re.split(r"[/\\]", word)[-1]), line)
	for node in nodes:
		called = dotted(node.func) if isinstance(node, ast.Call) else ""
		if called and STARTS.match(called):
			given = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "args"), None)
			word = first_word(given) if given else None
			if isinstance(word, ast.Name) and SYSTEM.match(called):
				add(values.get(word.id, ()), node.lineno)
			elif isinstance(given, ast.Constant) and not SYSTEM.match(called):
				pass	# a text for a function of the kit is no command
			elif word is not None:
				add(constants(word), node.lineno)
		elif isinstance(node, ast.List) and len(node.elts) > 1 and isinstance(node.elts[0], ast.Constant) and isinstance(node.elts[0].value, str):
			if any(re.match(r"--?\w|/[A-Z]+$", text) for text in constants(node.elts[1])):	# ["program", "-option", ...]
				add({node.elts[0].value} - SUBCOMMANDS, node.lineno)
		elif isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"(?m)^import \w", node.value):
			try:
				inner = programs(node.value)
			except SyntaxError:
				continue
			for name in inner:
				found.setdefault(name, node.lineno)
	return found


def modules(source, own):
	"""{module: line} of the imports of the Python SOURCE (text or nodes_of it) that are neither of the standard library nor in OWN."""
	found = {}
	for node in nodes_of(source):
		names = []
		if isinstance(node, ast.Import):
			names = [alias.name for alias in node.names]
		elif isinstance(node, ast.ImportFrom) and not node.level:
			names = [node.module]
		elif isinstance(node, ast.Call) and dotted(node.func) in ("__import__", "import_module", "importlib.import_module") and node.args:
			names = constants(node.args[0])
		for name in names:
			top = name.split(".")[0]
			if top and top not in sys.stdlib_module_names and top not in own:
				found.setdefault(top, node.lineno)
	return found


def refused(found, file):
	"""One line for each program of FOUND {program: line} which FILE, a path in the kit folder, may not start."""
	return ["%s:%s starts %s" % (file, line, name) for name, line in sorted(found.items())
	        if name not in ALLOWED and file not in OPTIONAL.get(name, ())]


def script_programs(text, shell=True):
	"""The commands of the shell script TEXT which are neither of its own functions nor in SHELL_WORDS."""
	forbidden = {name.lower(): "?" for name in re.findall(r"(?i)\b(powershell|pwsh)\b", text)}
	if not shell:
		return forbidden
	own = set(re.findall(r"(?m)^\s*(?:function\s+)?([\w-]+)\s*\(\)", text))
	text = re.sub(r"\bcase\b[^\n]*?\bin\b[^)\n]*\)", "", text)	# the first pattern of a case is no command
	names = {command.name for command in shell_commands.read(text, None) if command.name and NAME.fullmatch(command.name)}
	return forbidden | {name: "?" for name in names - own - SHELL_WORDS}


class Programs(unittest.TestCase):
	maxDiff = None

	@classmethod
	def setUpClass(cls):
		"""Read and parse every file once."""
		files = {path.relative_to(KIT).as_posix(): path for path in sorted(KIT.rglob("*.py")) if "__pycache__" not in path.parts}
		cls.sources = {file: nodes_of(path.read_text(encoding="utf-8")) for file, path in files.items() if not file.startswith("plugins/")}	# plugins are the user's

	def test_the_kit_starts_only_programs_of_the_list(self):
		bad, used = [], set()
		for file, source in self.sources.items():
			found = programs(source)
			used |= set(found)
			bad += refused(found, file)
		self.assertEqual(bad, [], "use the standard library, or add the program to ALLOWED with the reason")
		self.assertLess({"ps", "sh", "claude", "git", "caffeinate", "sysctl"}, used, "the reader no longer sees them")
		self.assertEqual(sorted({*ALLOWED, *OPTIONAL} - used - {"codex"}), [], "no code starts these any more: take them off the list")

	def test_the_kit_imports_only_the_standard_library(self):
		own = {path.stem for path in KIT.glob("*.py")} | {path.name for path in KIT.iterdir() if path.is_dir()} | {"provider_base", "smk_kit_loader", "smk_platform_compat", "smk_scan_worker"}
		bad = ["%s:%d imports %s" % (file, line, name) for file, source in self.sources.items() for name, line in modules(source, own).items()]
		self.assertEqual(bad, [])

	def test_the_scripts_start_only_programs_of_the_list(self):
		bad = []
		for path in (p for root in (KIT, ROOT / "examples", ROOT / "tests", ROOT)
		             for p in (root.iterdir() if root == ROOT else root.rglob("*")) if p.is_file()):
			if path.suffix.lower() in (".bat", ".cmd", ".sh", ".js", ".mjs", ".ts", ".ps1") or (
			    path.suffix.lower() == ".json" and {"templates", "examples"} & set(path.relative_to(ROOT).parts)):
				bad += ["%s names %s" % (path.relative_to(ROOT), name) for name in script_programs(path.read_text(encoding="utf-8"), shell=False)]
		for path in (KIT / "hook.sh", KIT / "smk-server.sh", ROOT / "smk-server.sh", ROOT / "tests" / "test-kit.sh"):
			found = script_programs(path.read_text(encoding="utf-8"))
			bad += ["%s starts %s" % (path.name, name) for name in found if name not in ALLOWED and path.name not in IN_SCRIPTS.get(name, ())]
		self.assertEqual(bad, [])

	def test_planted_programs_are_found(self):
		self.assertEqual(set(script_programs('{"powershell":"run"}\n@PwSh.EXE -NoProfile')) & {"powershell", "pwsh"}, {"powershell", "pwsh"})
		for source, name in (
				("import subprocess\nsubprocess.run(['docker', 'ps'])", "docker"), ("import subprocess\nsubprocess.Popen('node x.js', shell=True)", "node"),
				("import os\nos.system('curl http://x')", "curl"), ("import shutil\nshutil.which('jq')", "jq"),
				("import subprocess as _subprocess\nprogram = 'rsync'\n_subprocess.call([program, 'a', 'b'])", "rsync"),
				("import subprocess\nfor name in ('ps', 'htop'):\n\tsubprocess.run([name])", "htop"),
				("argv = ['/usr/local/bin/node', '-e', text]\nstart(argv)", "node"), ("PC.run_capture(['powershell.exe', '-Command', x])", "powershell"),
				("CODE = '''\nimport subprocess\nsubprocess.run([\"wget\", url])\n'''", "wget"), ("import subprocess\nsubprocess.run(['pip'] + more)", "pip")):
			with self.subTest(source=source):
				self.assertEqual(len(refused(programs(source), "smk/x.py")), 1, programs(source))
				self.assertIn("starts " + name, refused(programs(source), "smk/x.py")[0])
		self.assertEqual(len(refused({"git": 1}, "smk/x.py")), 1)	# only in the files of its row
		self.assertEqual(refused({"git": 1}, "git_guard.py"), [])
		self.assertEqual(refused(programs("import subprocess, sys\nsubprocess.run([sys.executable, '-I', x])\nrows = ['one', 'two']"), "smk/x.py"), [])
		self.assertEqual(set(script_programs("f() { :; }\nif command -v curl >/dev/null; then\n  f | jq . && docker run x\nfi\n")) & {"jq", "docker", "f"}, {"jq", "docker"})

	def test_planted_modules_are_found(self):
		self.assertEqual(modules("import os, requests\nfrom yaml import load\nfrom . import x\nimport smk.base\nimport_module('numpy.linalg')", {"smk"}),
		                 {"requests": 1, "yaml": 2, "numpy": 5})


if __name__ == "__main__":
	unittest.main()
