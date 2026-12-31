"""hook_client.py with a server that does not answer: a Stop call leaves no file in the waiting folder and one log line, a record
hook waits there. ROOT = argv[1]."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


class NoAnswer(unittest.TestCase):
	"""The hook client when the server does not answer."""
	def run_client(self, name):
		"""Run the client for hook NAME against a server that never answers -> (waiting files, log text)."""
		with tempfile.TemporaryDirectory() as tmp:
			root = Path(tmp).resolve()
			kit = root / "session-master-kit"
			tkit.copy_kit(kit, tkit.kit_dir(root=ROOT), skip=(".state", "plugins", "briefs", "__pycache__"))
			state = root / "state"
			state.mkdir()
			body = root / "body"
			body.write_text("{}")
			env = dict(SESSION_MASTER_DIR=str(state), SESSION_MASTER_PROJECT_DIR=str(root), HOME=str(root), USERPROFILE=str(root))
			code = ("import sys, runpy\n"
			        "g = runpy.run_path(sys.argv[1], run_name='client')\n"
			        "m = g['main']\n"
			        "def wait(home, server_client, name):\n"
			        "    server_client.read_key = lambda state: 'k'\n"
			        "    return {'port': 1}\n"
			        "m.__globals__['_wait_for_server'] = wait\n"
			        "m.__globals__['_send'] = lambda *a: None\n"
			        "sys.exit(m([sys.argv[2], 'request-0001', sys.argv[3]]))\n")
			import subprocess
			r = subprocess.run([sys.executable, "-c", code, str(kit / "hook_client.py"), name, str(body)], cwd=root, env=dict(os.environ, **env),
			                   capture_output=True, text=True, timeout=300)
			self.assertEqual(r.returncode, 0, r.stderr)
			waiting = state / "server-waiting"
			log = state / "hook-errors.log"
			return (sorted(os.listdir(waiting)) if waiting.is_dir() else []), (log.read_text() if log.is_file() else "")

	def test_stop_hook_is_not_kept(self):
		"""One log line, no file."""
		files, log = self.run_client("stop-hook")
		self.assertEqual(files, [])
		self.assertEqual([line.split()[2] for line in log.splitlines() if "stop-hook" in line], ["skipped"])

	def test_record_hook_waits(self):
		"""A session hook waits for the server."""
		files, _ = self.run_client("session-hook")
		self.assertEqual(len(files), 1)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
