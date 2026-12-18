"""Build and install a wheel offline in a disposable environment."""
import os
import shutil
import zipfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from setup_fixture import KIT, ROOT, SetupCase


class Setup(SetupCase):
    """Check wheel contents and entry points."""
    def test_offline_wheel(self):
        """A wheel built offline from a source copy contains every kit file."""
        src = self.base / "source"
        shutil.copytree(KIT, src / KIT.name, ignore=shutil.ignore_patterns(".state", "plugins", "briefs", "session-master-config.json", "__pycache__"))
        for file in ("README.md", "LICENSE", "pyproject.toml", "CHANGELOG.md", "VERSION"):
            shutil.copy(ROOT / file, src)
        pip = (sys.executable, "-I", "-m", "pip")
        self.command(*pip, "wheel", "--no-deps", "--no-build-isolation", "--no-cache-dir", src, cwd=self.base)
        wheel = next(self.base.glob("*.whl"))
        with zipfile.ZipFile(wheel) as archive:
            for file in (src / KIT.name).rglob("*"):
                if file.is_file() and file.name != ".DS_Store":
                    self.assertIn("session_master_kit/" + file.relative_to(src / KIT.name).as_posix(), archive.namelist())
        venv = self.base / "venv"
        self.command(sys.executable, "-I", "-m", "venv", "--without-pip", venv)
        self.command(*pip, "--python", venv, "install", "--no-deps", wheel)
        for name in ("VERSION", "CHANGELOG.md"):
            self.assertEqual((venv / "share" / KIT.name / name).read_bytes(), (ROOT / name).read_bytes())
        def script(name):
            """Return the path of the console script NAME in the temp virtual environment."""
            return venv / "Scripts" / (name + ".exe") if os.name == "nt" else venv / "bin" / name
        self.assertIn("setup", self.command(script("session-master-kit"), "--help"))
        self.assertEqual(self.command(script("smk"), "--version").strip(), (KIT / "VERSION").read_text().strip())
        self.command(script("smk"), "setup", "--yes", "--provider", "codex")
        child = self.project / "nested"
        child.mkdir()
        (self.project / KIT.name / "VERSION").write_text("11.12.13")
        self.assertIn("11.12.13", self.command(script("smk"), "version", cwd=child))


if __name__ == "__main__":
    unittest.main(verbosity=2)
