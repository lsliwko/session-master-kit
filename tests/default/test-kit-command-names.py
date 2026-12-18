#!/usr/bin/env python3
"""The command table of the module `master`: every built-in command is one `Command` row with a handler, a usage line and help blocks;
the rows are the names a plugin cannot register (BUILTIN_COMMANDS) and the commands `help CMD` knows. The rows are read from the syntax
tree of the file that holds it, not from a second list.
Usage: python3 -I tests/default/test-kit-command-names.py [KIT_ROOT]"""
import ast
import os
import re
import subprocess
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))
KIT = os.path.join(ROOT, "session-master-kit")
TABLE = tkit.master_source("\nCOMMANDS = (\n", folder=KIT)	# the module that holds the command table
HELP_FILE = tkit.master_source("\nHELP = {\n", folder=KIT)	# the module that holds the help blocks


def module_functions(module):
	"""Names of the functions that the module `smk.cli.X` (named as text in the table) defines."""
	with open(os.path.join(KIT, *module.split(".")) + ".py", encoding="utf-8") as f:
		return {n.name for n in ast.parse(f.read()).body if isinstance(n, ast.FunctionDef)}


def tree(path=None):
	"""Syntax tree of the file with the command table (or of PATH)."""
	with open(path or TABLE, encoding="utf-8") as f:
		return ast.parse(f.read())


def rows():
	"""The `Command(...)` calls of the COMMANDS table."""
	for node in ast.walk(tree()):
		if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "COMMANDS" for t in node.targets):
			return [c for c in node.value.elts if isinstance(c, ast.Call)]
	raise AssertionError("COMMANDS not found")


def help_keys():
	"""Keys of the HELP dictionary."""
	for node in ast.walk(tree(HELP_FILE)):
		if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "HELP" for t in node.targets):
			return [k.value for k in node.value.keys]
	raise AssertionError("HELP not found")


class CommandTable(unittest.TestCase):
	"""Shape of the command table."""

	def test_rows_are_complete_and_unique(self):
		"""More than 80 rows, unique names, a handler function that exists, a usage line and known help blocks."""
		keys = set(help_keys())
		names = []
		for call in rows():
			name = call.args[0].value
			names.append(name)
			self.assertRegex(name, r"^[a-z][a-z0-9-]*$")
			module, _, function = call.args[1].value.partition(":")	# the handler is named as text "module:function"
			self.assertIn(function, module_functions(module), name)
			self.assertTrue(call.args[2].value.startswith(name), name)
			blocks = [e.value for e in call.args[3].elts]
			self.assertTrue(blocks, name)
			self.assertEqual(sorted(set(blocks) - keys), [], name)
		self.assertGreater(len(names), 80)
		self.assertEqual(len(names), len(set(names)))

	def test_every_command_block_is_used(self):
		"""A help block that documents a command is named by at least one row."""
		used = {e.value for call in rows() for e in call.args[3].elts}
		with open(HELP_FILE, encoding="utf-8") as f:
			text = f.read()
		for key in help_keys():
			m = re.search(r'^\t"%s": """(.*?)""",\n' % re.escape(key), text, re.S | re.M)
			if key.startswith("text-") or (m and "master.py " not in m.group(1)):
				continue
			self.assertIn(key, used, key)

	def test_builtin_commands_follow_the_table(self):
		"""BUILTIN_COMMANDS is the set of the row names and `help CMD` prints an entry for each of them."""
		code = ("import sys, io, contextlib; sys.path.insert(0, sys.argv[1]); import master\n"
		        "print(' '.join(sorted(master.BUILTIN_COMMANDS)))\n"
		        "for c in master.COMMANDS:\n"
		        "    with contextlib.redirect_stdout(io.StringIO()): r = master.help_command(c.name)\n"
		        "    if r: print('NO HELP', c.name)")
		r = subprocess.run([sys.executable, "-I", "-c", code, KIT], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
		lines = r.stdout.decode().splitlines()
		self.assertEqual(r.returncode, 0, r.stderr[-500:])
		self.assertEqual(lines[0].split(), sorted(call.args[0].value for call in rows()))
		self.assertEqual(lines[1:], [])

	def loaded_cli_modules(self, command):
		"""Names of the smk.cli modules that are loaded after master.py ran COMMAND in a temporary project."""
		import tempfile
		with tempfile.TemporaryDirectory() as tmp:
			proj, state = os.path.join(tmp, "p"), os.path.join(tmp, "s")
			os.makedirs(proj)
			code = ("import sys, runpy\nsys.argv = ['master.py', %r]\n"
			        "try:\n    runpy.run_path(%r, run_name='__main__')\nexcept SystemExit:\n    pass\n"
			        "print(' '.join(sorted(m for m in sys.modules if m.startswith('smk.cli.'))))" % (command, os.path.join(KIT, "master.py")))
			env = tkit.clean_env(CLAUDE_PROJECT_DIR=proj, SESSION_MASTER_DIR=state, MASTER_NO_PLUGINS="1", HOME=tmp)
			r = subprocess.run([sys.executable, "-I", "-c", code], env=env, cwd=proj, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
		self.assertEqual(r.returncode, 0, r.stderr[-500:])
		return r.stdout.decode().splitlines()[-1].split()

	def test_handlers_are_loaded_on_use(self):
		"""A hook loads no command module, `version` only the dispatch; a handler module appears when its command runs."""
		self.assertEqual(self.loaded_cli_modules("hook"), [])
		version = self.loaded_cli_modules("version")
		self.assertNotIn("smk.cli.checks", version)
		self.assertEqual([m for m in version if m.endswith("_commands")], ["smk.cli.kit_commands"])
		self.assertIn("smk.cli.item_commands", self.loaded_cli_modules("t-list"))


if __name__ == "__main__":
	unittest.main()
