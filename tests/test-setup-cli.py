#!/usr/bin/env python3
"""Project-only setup checks. --wheel also runs an offline, disposable install."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "session-master-kit"
WHEEL = "--wheel" in sys.argv
if WHEEL:
    sys.argv.remove("--wheel")


class Setup(unittest.TestCase):
    """The setup command: hooks merge, backup, repeat runs and the offline wheel."""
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
                                capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def setup(self, *args, **kwargs):
        """Run `installer.py setup` with ARGS."""
        return self.command(sys.executable, "-IB", KIT / "installer.py", "setup", *args, **kwargs)

    def test_detection_preview_and_refusal(self):
        """Check: detection preview and refusal."""
        self.assertIn(".claude/settings.json", self.setup("--dry-run").replace("\\", "/"))
        self.setup("--provider", "claude", stdin="n\n", code=1)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_merge_backup_and_repeat(self):
        """Setup merges hooks with a backup of the old file; a second run changes nothing."""
        template = "hooks.claude" + (".windows" if os.name == "nt" else "") + ".example.json"
        existing = json.loads((KIT / "templates" / template).read_text())["hooks"]["PreToolUse"][0]
        existing["hooks"] = [dict(existing["hooks"][0], timeout=123), {"command": "custom"}]
        initial = json.dumps({"extra": 23, "hooks": {"PreToolUse": [existing]}}).encode()
        self.settings.parent.mkdir()
        self.settings.write_bytes(initial)
        args = [value for host in ("claude", "codex", "cursor", "gemini-cli", "antigravity", "windsurf", "copilot")
                for value in ("--provider", host)]
        self.setup(*args, stdin="yes\n")
        merged = json.loads(self.settings.read_bytes())
        self.assertEqual(merged["extra"], 23)
        commands = merged["hooks"]["PreToolUse"][0]["hooks"]
        self.assertEqual(commands[:2], existing["hooks"])
        self.assertEqual(len({item["command"] for item in commands}), len(commands))
        self.assertEqual(Path(str(self.settings) + ".bak").read_bytes(), initial)
        for rel in (".codex/hooks.json", ".cursor/hooks.json", ".gemini/settings.json", ".agents/hooks.json",
                    ".windsurf/hooks.json", ".github/hooks/session-master.json"):
            self.assertIn("master.py", (self.project / rel).read_text())
        self.assertEqual(self.setup(*args, "--yes").count("unchanged /" if os.name != "nt" else "unchanged "), 7)
        self.assertEqual(len(list(self.project.rglob("*.bak*"))), 1)

    def test_invalid_files_remain_untouched(self):
        """Check: invalid files remain untouched."""
        self.settings.parent.mkdir()
        for invalid in ("{", "[]", '{"hooks": []}', '{"hooks":{}, "hooks":{}}', '{"hooks":{"PreToolUse":{}}}'):
            self.settings.write_text(invalid)
            self.setup("--provider", "claude", "--yes", code=2)
            self.assertEqual(self.settings.read_text(), invalid)
            self.assertFalse((self.project / "session-master-kit").exists())

    def test_devin_desktop_hooks(self):
        """Detect Devin Desktop and merge its standalone hooks file alongside Cascade's."""
        (Path(self.env["HOME"]) / ".devin").mkdir()
        rel = ".devin/hooks.v1.json"
        self.assertIn(rel, self.setup("--dry-run").replace("\\", "/"))
        path = self.project / rel
        path.parent.mkdir()
        custom = {"matcher": "^exec$", "hooks": [{"type": "command", "command": "custom"}]}
        initial = json.dumps({"PreToolUse": [custom]}).encode()
        path.write_bytes(initial)
        self.setup("--provider", "devin-desktop", "--provider", "windsurf", "--yes")
        updated = json.loads(path.read_bytes())
        self.assertNotIn("hooks", updated)
        self.assertEqual(updated["PreToolUse"][0]["hooks"][0], custom["hooks"][0])
        self.assertIn("master.py hook", updated["PreToolUse"][0]["hooks"][1]["command"])
        self.assertEqual(path.with_suffix(".json.bak").read_bytes(), initial)
        self.assertTrue((self.project / ".windsurf/hooks.json").is_file())
        self.assertEqual(self.setup("--provider", "devin-desktop", "--yes").count("unchanged "), 1)

    @unittest.skipIf(os.name == "nt", "symlink permissions vary on Windows")
    def test_no_symlink_escape(self):
        """Check: no symlink escape."""
        (self.project / ".claude").symlink_to(self.env["HOME"], target_is_directory=True)
        self.setup("--provider", "claude", "--yes", code=2)
        self.assertFalse(self.settings.exists())

    @unittest.skipUnless(WHEEL, "pass --wheel with setuptools 70.1+ and pip installed")
    def test_offline_wheel(self):
        """A wheel built offline from a source copy contains every kit file."""
        src = self.base / "source"
        shutil.copytree(KIT, src / KIT.name, ignore=shutil.ignore_patterns(".state", "plugins", "briefs", "session-master-config.json", "__pycache__"))
        for file in ("README.md", "LICENSE", "pyproject.toml"):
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
    unittest.main()
