#!/usr/bin/env python3
"""`plugins` and `plugins --check` name the names of the one-file master.py that a loaded plugin uses (answered by the compatibility layer) and
names master.py does not have, as NOTE lines that leave the exit code alone.
Usage: python3 test-kit-plugin-name-uses.py [KIT_ROOT]"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = os.path.abspath(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
KIT = os.path.join(ROOT, "session-master-kit")
PLUGIN = '''"""Uses names of master.py."""
import sys


def register(api):
	"""Register one command that reads the master module."""
	def run(args):
		M = sys.modules.get("__main__")
		M.claim("x")
		print(M.CONFIG, M.no_such_name_anywhere)
	api.command("uses-names", run)
'''


class NameUses(unittest.TestCase):
	"""A temporary project with a copy of the kit and one plugin."""

	def run_plugins(self, *args):
		"""Run `master.py plugins ARGS` in a temp project holding PLUGIN; return (exit code, output)."""
		with tempfile.TemporaryDirectory(prefix="kitnameuses-") as tmp:
			proj = os.path.join(tmp, "p")
			kit = os.path.join(proj, "session-master-kit")
			shutil.copytree(KIT, kit, ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
			os.makedirs(os.path.join(kit, "plugins"))
			with open(os.path.join(kit, "plugins", "uses_names.py"), "w", encoding="utf-8") as f:
				f.write(PLUGIN)
			env = {k: v for k, v in os.environ.items() if "MASTER" not in k and "PROJECT_DIR" not in k}
			env.update(HOME=tmp, SESSION_MASTER_DIR=os.path.join(tmp, "s"), CLAUDE_PROJECT_DIR=proj)
			r = subprocess.run([sys.executable, "-I", os.path.join(kit, "master.py"), "plugins"] + list(args), cwd=proj, env=env,
			                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
		return r.returncode, r.stdout.decode("utf-8", "replace")

	def test_notes_name_the_uses(self):
		"""The moved names and the unknown name are listed; `plugins --check` still ends with OK and exit 0."""
		for args in ((), ("--check",)):
			rc, out = self.run_plugins(*args)
			self.assertEqual(rc, 0, out)
			self.assertRegex(out, r"NOTE     uses_names: uses names of the old master.py, answered by the compatibility layer: CONFIG, claim\n")
			self.assertIn("NOTE     uses_names: uses names master.py does not have: no_such_name_anywhere\n", out)
		self.assertIn("plugins --check: OK", out)


if __name__ == "__main__":
	unittest.main()
