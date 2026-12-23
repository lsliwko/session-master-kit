"""Project-only setup checks."""
import json
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from setup_fixture import KIT, ROOT, SetupCase


class Setup(SetupCase):
    """Check hook merging, backup and repeat installs."""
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
        gemini = self.project / ".gemini/settings.json"
        gemini.parent.mkdir()
        custom = {"hooks": [{"type": "command", "command": "custom-compress", "timeout": 123}]}
        gemini_initial = {"model": {"compressionThreshold": 0.345, "name": "gemini-2.5-pro"},
                          "hooks": {"PreCompress": [custom]}, "extra": 17}
        gemini.write_text(json.dumps(gemini_initial))
        args = [value for host in ("claude", "codex", "cursor", "gemini-cli", "antigravity", "windsurf", "copilot")
                for value in ("--provider", host)]
        self.setup(*args, stdin="yes\n")
        merged = json.loads(self.settings.read_bytes())
        self.assertEqual(merged["extra"], 23)
        commands = merged["hooks"]["PreToolUse"][0]["hooks"]
        self.assertEqual(commands[:2], existing["hooks"])
        self.assertEqual(len({item["command"] for item in commands}), len(commands))
        self.assertEqual(self.backup(self.settings), initial)
        for rel in (".codex/hooks.json", ".cursor/hooks.json", ".gemini/settings.json", ".agents/hooks.json",
                    ".windsurf/hooks.json", ".github/hooks/session-master.json"):
            self.assertRegex((self.project / rel).read_text(), r'session-master-kit/hook\.sh(\\")? hook"')
        gemini_merged = json.loads(gemini.read_bytes())
        self.assertEqual(gemini_merged["model"], gemini_initial["model"])
        self.assertEqual(gemini_merged["extra"], 17)
        self.assertEqual(gemini_merged["hooks"]["PreCompress"][0]["hooks"][0], custom["hooks"][0])
        self.assertIn("hook.sh\" event-hook", gemini_merged["hooks"]["PreCompress"][0]["hooks"][1]["command"])
        self.assertIn("hook.sh\" main-context", gemini_merged["hooks"]["BeforeAgent"][0]["hooks"][0]["command"])
        self.assertEqual(json.loads(self.backup(gemini)), gemini_initial)
        self.assertEqual(self.setup(*args, "--yes").count("unchanged /" if os.name != "nt" else "unchanged "), 7)
        self.assertEqual(len(tkit.kept(self.settings, "old", self.env)) + len(tkit.kept(gemini, "old", self.env)), 2)
        self.assertFalse(list(self.project.rglob("*.bak*")))

    def backup(self, path):
        """Content of the one backup of the settings file PATH."""
        name, = tkit.kept(path, "old", self.env)
        return Path(name).read_bytes()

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
        self.assertIn("hook.sh hook", updated["PreToolUse"][0]["hooks"][1]["command"])
        self.assertEqual(self.backup(path), initial)
        self.assertTrue((self.project / ".windsurf/hooks.json").is_file())
        self.assertEqual(self.setup("--provider", "devin-desktop", "--yes").count("unchanged "), 1)

    @unittest.skipIf(os.name == "nt", "symlink permissions vary on Windows")
    def test_no_symlink_escape(self):
        """Check: no symlink escape."""
        (self.project / ".claude").symlink_to(self.env["HOME"], target_is_directory=True)
        self.setup("--provider", "claude", "--yes", code=2)
        self.assertFalse(self.settings.exists())

if __name__ == "__main__":
    unittest.main(verbosity=2)
