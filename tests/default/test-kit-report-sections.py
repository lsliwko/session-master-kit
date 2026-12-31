"""Usage and help of `report --by` name every section the command accepts."""
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit

SECTIONS = "task|category|kind|model|provider|kit|activity|tool|file|questions|estimates"


class ReportSections(unittest.TestCase):
	def run_master(self, *args):
		home = kit.temp_dir()
		done = subprocess.run([sys.executable, "-I", kit.kit_path("master.py"), *args], cwd=home, capture_output=True, text=True, timeout=300,
		                      env=kit.clean_env(HOME=home, SESSION_MASTER_PROJECT=home))
		return done.stdout + done.stderr

	def test_help_and_usage_name_every_section(self):
		for args in (("help", "report"), ("report", "--by", "nothing")):
			with self.subTest(args=args):
				self.assertIn("[--by " + SECTIONS + "]", self.run_master(*args))

	def test_command_table_usage_names_every_section(self):
		code = "import sys; sys.path.insert(0, sys.argv[1]); from smk.cli import table; print(next(c.usage for c in table.COMMANDS if c.name == 'report'))"
		done = subprocess.run([sys.executable, "-I", "-c", code, os.path.dirname(kit.kit_path("master.py"))], capture_output=True, text=True, timeout=300)
		self.assertIn("[--by " + SECTIONS + "]", done.stdout + done.stderr)


if __name__ == "__main__":
	unittest.main()
