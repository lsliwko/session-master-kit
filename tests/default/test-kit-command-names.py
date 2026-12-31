#!/usr/bin/env python3
"""The command table of the module `master`: every built-in command is one `Command` row with a handler, a usage line and help blocks;
the rows are the names a plugin cannot register (BUILTIN_COMMANDS) and the commands `help CMD` knows. The rows are read from the syntax
tree of the file that holds it, not from a second list.
Usage: python3 -I tests/default/test-kit-command-names.py [KIT_ROOT]"""
import ast
import os
from pathlib import Path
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

	def test_source_and_fixture_names(self):
		self.check_help_blocks()
		self.check_fixture_names()
		self.check_sources()

	def check_help_blocks(self):
		used = {e.value for call in rows() for e in call.args[3].elts}
		help_text = tkit.read(HELP_FILE)
		for key in help_keys():
			block = re.search(r'^\t"%s": """(.*?)""",\n' % re.escape(key), help_text, re.S | re.M)
			if not key.startswith("text-") and (not block or "master.py " in block[1]):
				self.assertIn(key, used)

	def check_fixture_names(self):
		for label in ("11.9.0", "step5", "removed"):
			lines = tkit.read(os.path.join(tkit.TESTS, "data", "master-names-%s.txt" % label)).splitlines()
			names = [line.split(" # ")[0].strip() for line in lines if line.strip() and not line.startswith("#")]
			for name in names:
				self.assertRegex(name, r"^[A-Za-z_]\w*$", label)
			if label != "removed":
				self.assertEqual(names, sorted(set(names)), label)

	def check_sources(self):
		refusals = tkit.load_path("refusals", Path(__file__).with_name("test-kit-refusal-texts.py"))
		reasons = refusals.REASONS.copy()
		excluded = {"tests", "providers", "__pycache__", ".state", "smk"}
		for path in Path(KIT).rglob("*.py"):
			rel = path.relative_to(KIT)
			source = path.read_bytes()
			if not excluded.intersection(rel.parts[:-1]) and path.name not in ("kit_loader.py", "dashboard_metrics.py"):
				self.assertFalse(b'"providers", "__init__.py"' in source, rel)
			if rel.parts[0] == "plugins":
				continue
			module = ast.parse(source, filename=str(path))
			names = [n.name for n in module.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
			self.assertEqual(names, list(dict.fromkeys(names)), rel)
			if rel.as_posix() in reasons:
				expected = reasons.pop(rel.as_posix())
				self.assertEqual(len(list(refusals.named(module, expected))), len(expected), rel)
			if rel == Path("ledger.py") or rel.parent == Path("smk/ledger"):
				self.assertLess(len(source.splitlines()), 200 if rel == Path("ledger.py") else 600, rel)
		self.assertFalse(reasons)

	def test_builtin_commands_follow_the_table(self):
		"""BUILTIN_COMMANDS is the set of the row names and `help CMD` prints an entry for each of them."""
		code = ("import sys, io, contextlib; sys.path.insert(0, sys.argv[1]); import master\n"
		        "print(' '.join(sorted(master.BUILTIN_COMMANDS)))\n"
		        "for c in master.COMMANDS:\n"
		        "    with contextlib.redirect_stdout(io.StringIO()): r = master.help_command(c.name)\n"
		        "    if r: print('NO HELP', c.name)")
		r = subprocess.run([sys.executable, "-I", "-c", code, KIT], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
		lines = r.stdout.decode().splitlines()
		self.assertEqual(r.returncode, 0, r.stderr[-500:])
		self.assertEqual(lines[0].split(), sorted(call.args[0].value for call in rows()))
		self.assertEqual(lines[1:], [])


if __name__ == "__main__":
	unittest.main()
