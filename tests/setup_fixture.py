"""Isolated project and CLI for installer and packaging tests."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "session-master-kit"


class SetupCase(unittest.TestCase):
    """Run installer commands in an empty temporary project."""
    def setUp(self):
        """Create the temp project, home folder and environment."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / "project with spaces"
        self.project.mkdir()
        home = self.base / "home"
        (home / ".claude").mkdir(parents=True)
        self.env = dict(PATH=os.environ["PATH"], HOME=str(home), USERPROFILE=str(home),
                        PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
        if os.name == "nt":  # no program starts without these
            self.env.update({k: os.environ[k] for k in ("SYSTEMROOT", "PATHEXT", "COMSPEC", "TEMP", "TMP") if k in os.environ})
        self.settings = self.project / ".claude/settings.json"

    def command(self, *args, cwd=None, stdin="", code=0):
        """Run ARGS in the project (stdin STDIN) and check the exit code is CODE; return the result."""
        result = subprocess.run(args, input=stdin, cwd=cwd or self.project, env=self.env,
                                capture_output=True, text=True, timeout=1500)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def setup(self, *args, **kwargs):
        """Run `installer.py setup` with ARGS."""
        return self.command(sys.executable, "-IB", KIT / "installer.py", "setup", *args, **kwargs)
