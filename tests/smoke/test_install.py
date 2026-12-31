"""Python-only checks for platform imports and a fresh installation."""
import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
PYTHON = [sys.executable, "-I", "-B", "-X", "utf8"]


class Install(unittest.TestCase):
	"""Check the checkout and its installed command."""
	def test_quick_start(self):
		"""Keep the agent installation link first in the README's Quick start section."""
		lines = iter((ROOT / "README.md").read_text(encoding="utf-8").splitlines())
		self.assertTrue(any(line.rstrip().casefold() == "## quick start" for line in lines), "README.md is missing ## Quick start")
		first = next((line for line in lines if line.strip()), None)
		url = "https://github.com/lsliwko/session-master-kit"
		self.assertEqual(first, f"Ask your agent to install from [{url}]({url})", "The installation link must come first under ## Quick start")

	def test_report_link(self):
		"""Keep the arXiv report as the first link after the version in the README."""
		lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
		found = [match for match in (re.match(r"\*\*Version \d+\.\d+\.\d+\*\*", line) for line in lines) if match]
		self.assertEqual(len(found), 1, "README.md needs one line that starts with **Version X.Y.Z**")
		link = re.search(r"\[([^\]]*)\]\(([^)]*)\)", found[0].string[found[0].end():])
		self.assertEqual(link and link.groups(), ("Technical Report (arXiv)", "https://arxiv.org/abs/2612.39690"),
		                 "The arXiv report must be the first link after the version in README.md")

	def test_syntax(self):
		"""Compile without importing modules or writing bytecode into the checkout."""
		for folder in (KIT, ROOT / "tests", ROOT / "examples"):
			for path in folder.rglob("*.py"):
				compile(path.read_bytes(), str(path), "exec")

	def test_platform_imports(self):
		"""Platform-specific modules must be imported behind a guard."""
		bad = []
		for folder in (KIT, ROOT / "examples"):
			for path in folder.rglob("*.py"):
				for node in ast.parse(path.read_bytes(), filename=str(path)).body:
					if isinstance(node, ast.Import):
						names = [alias.name for alias in node.names]
					elif isinstance(node, ast.ImportFrom):
						names = [node.module]
					else:
						continue
					if {"fcntl", "msvcrt"}.intersection(names):
						bad.append("%s:%d" % (path.relative_to(ROOT), node.lineno))
		if bad:
			raise ValueError("unguarded platform imports in " + ", ".join(bad))

	def test_install(self):
		"""Check a fresh installation and its version without the full process-table self-test."""
		self.check_install(())

	@staticmethod
	def check_install(commands):
		"""Install a temporary kit and run any extra integration commands before checking its version."""
		with tempfile.TemporaryDirectory(prefix="kit smoke ") as tmp:
			project = Path(tmp) / "project"
			project.mkdir()
			env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER_", "CLAUDE_", "MASTER_", "SMK_AGENT_"))}
			env.update(PATH="", HOME=tmp, USERPROFILE=tmp, SESSION_MASTER_PROJECT_DIR=str(project),
			           SESSION_MASTER_DIR=str(Path(tmp) / "state"), MASTER_NO_CAFFEINE="1")
			source = tkit.copy_kit(Path(tmp) / KIT.name)
			subprocess.run(PYTHON + [source / "master.py", "install", project, "--no-self-test"], cwd=project, env=env, check=True, timeout=750)
			cmd = PYTHON + [project / KIT.name / "master.py"]
			for arg in commands:
				subprocess.run(cmd + [arg], cwd=project, env=env, check=True, timeout=150)
			version = subprocess.check_output(cmd + ["version"], cwd=project, env=env, timeout=150).decode().strip()
			print(version)
			if version != (ROOT / "VERSION").read_text(encoding="ascii").strip():
				raise ValueError("installed version does not match VERSION")
