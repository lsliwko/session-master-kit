#!/usr/bin/env python3
"""`master.py gate`, the fast part: closed without a person, the fixed command list, one project, `person-off`. Made-up project, no
index, no ssh. The boundaries in full: tests/integration/check_gate.py."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)


@unittest.skipIf(os.name == "nt", "the gate is for sshd of a POSIX system")
class Gate(unittest.TestCase):
	def test_closed_then_one_reader(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		base = Path(tmp.name).resolve()
		home, kit = base / "home", base / "home" / "session-master-kit"
		for folder in (home, base / "extra"):
			folder.mkdir()
		tkit.copy_kit(str(kit))
		settings = {"state_dir": str(base / "state"), "projects": {"extra": {"folder": str(base / "extra")}}}
		(kit / "session-master.json").write_text(json.dumps(settings))
		env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX", "MASTER_"))}
		env.update(SESSION_MASTER_SERVER="off", HOME=str(base))

		def run(*args, command=None):
			found = subprocess.run([sys.executable, "-I", str(kit / "master.py"), *args], capture_output=True, text=True, cwd=str(home),
			                       env=env if command is None else dict(env, SSH_ORIGINAL_COMMAND=command), timeout=300)
			return found.returncode, found.stdout + found.stderr

		def call(command):
			return run("gate", "--person", "reader", command=command)

		self.assertEqual(call("help"), (1, "refused: no access\n"))
		blob = b"".join(len(part).to_bytes(4, "big") + part for part in (b"ssh-ed25519", bytes(32)))
		(base / "key.pub").write_text("ssh-ed25519 %s made-up\n" % base64.b64encode(blob).decode())
		code, text = run("person-add", "reader", "--role", "reader", "--project", "extra", "--key-file", str(base / "key.pub"))
		self.assertEqual(code, 0, text)
		self.assertEqual(call("whoami"), (0, "reader, reader; projects: extra; question texts: none\n"))
		self.assertEqual(call("help; id"), (1, "refused: unknown command; try: help\n"))
		code, text = call("query 'select * from sqlite_master'")
		self.assertTrue(code == 1 and text.startswith("refused: ") and str(base) not in text, text)
		# an entry that moves out of the reader's project is gone at the next call, also within the minute a database is kept
		code, text = run("t-add", "--title", "moving title", "--project", "extra", "what to do")
		self.assertEqual(code, 0, text)
		self.assertIn("moving title", call("query 'select title from v_tasks'")[1])
		code, text = run("t-project", "1", "home")
		self.assertEqual(code, 0, text)
		self.assertEqual(call("query 'select title from v_tasks'"), (0, '{"columns": ["title"], "rows": []}\n'))
		self.assertEqual(run("person-off", "reader")[0], 0)
		self.assertEqual(call("whoami"), (1, "refused: no access\n"))


if __name__ == "__main__":
	unittest.main()
