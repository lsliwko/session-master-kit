#!/usr/bin/env python3
"""Offline tests of question-picture validation, metadata and discovery."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.path.insert(0, str(KIT))
import platform_compat as PC

_spec = importlib.util.spec_from_file_location("question_pictures_test", KIT / "question_pictures.py")
QP = importlib.util.module_from_spec(_spec)
QP.M = SimpleNamespace(PC=PC, P=SimpleNamespace(is_home_or_parent=lambda path: Path(path) in Path.home().parents or Path(path) == Path.home()))
_spec.loader.exec_module(QP)

PNG = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + b"\0\0\0\x13\0\0\0\x0b"
GIF = b"GIF89a\x13\0\x0b\0"
WEBP = b"RIFF\0\0\0\0WEBP"


class QuestionPictures(unittest.TestCase):
    """Validate formats and keep question attachments stable as files change."""

    def setUp(self):
        """Create separate project and Desktop anchors."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        desktop = self.root / "home" / "Desktop"
        desktop.mkdir(parents=True)
        self.addCleanup(QP._roots.cache_clear)
        home = str(desktop.parent)
        env = patch.dict(os.environ, {"HOME": home, "USERPROFILE": home})
        env.start()
        self.addCleanup(env.stop)
        self.desktop = desktop

    def test_headers_and_dimensions(self):
        """Read all supported headers, including the three WebP encodings and JPEG marker padding."""
        jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xff\xc0\x00\x07\x08\0\x0b\0\x13\xff\xd9"
        width_height = (18 | (10 << 14)).to_bytes(4, "little")
        pictures = {
            "picture.png": (PNG, "image/png"),
            "picture.gif": (GIF, "image/gif"),
            "picture.jpeg": (jpeg, "image/jpeg"),
            "extended.webp": (WEBP + b"VP8X" + b"\0" * 8 + b"\x12\0\0\x0a\0\0", "image/webp"),
            "lossy.webp": (WEBP + b"VP8 " + b"\0" * 7 + b"\x9d\x01\x2a\x13\x80\x0b\x40", "image/webp"),
            "lossless.webp": (WEBP + b"VP8L" + b"\0" * 4 + b"\x2f" + width_height + b"\0" * 5, "image/webp"),
        }
        for name, (body, _) in pictures.items():
            (self.project / name).write_bytes(body)
        rows = list(QP.entries(str(self.project), "", pictures, dimensions=True))
        self.assertEqual(len(rows), len(pictures))
        for (row, path), (name, expected) in zip(rows, pictures.items()):
            self.assertEqual(row["name"], name)
            self.assertEqual((row["width"], row["height"]), (19, 11), name)
            self.assertEqual(QP.read(path), expected)

    def test_recognized_headers_without_dimensions(self):
        """A recognized signature without a size marker gives attachment metadata without dimensions."""
        for name, header in (("short.jpg", b"\xff\xd8\xff\xda\x00\x08" + b"\0" * 8),
                             ("short.webp", WEBP + b"JUNK" + b"\0" * 14)):
            (self.project / name).write_bytes(header)
            rows = list(QP.entries(str(self.project), "", [name], dimensions=True))
            self.assertEqual(rows[0][0], {"index": 0, "name": name, "available": True})

    def test_scopes_and_validation(self):
        """Accept only scoped paths to supported files and preserve first attachment order."""
        picture = self.desktop / "preview.png"
        picture.write_bytes(PNG)
        self.assertEqual(QP.validate(str(self.project), ["~/Desktop/preview.png", str(picture)]), [str(picture)])
        (self.project / "unsupported.svg").write_bytes(PNG)
        for invalid, reason in (("", "invalid picture path"), ("bad\n.png", "invalid picture path"),
                                ("https://example.invalid/a.png", "invalid picture path"),
                                ("../preview.png", "cannot contain"), (str(self.root / "outside.png"), "must be inside"),
                                ("unsupported.svg", "use a PNG")):
            with self.subTest(path=invalid), self.assertRaisesRegex(ValueError, reason):
                QP.validate(str(self.project), [invalid])

    def test_directory_limit_and_indices(self):
        """Skip missing folders and invalid or duplicate pictures, preserving indices for later files."""
        folder = self.project / "preview set"
        folder.mkdir()
        for index in range(14):
            (folder / ("%02d.png" % index)).write_bytes(PNG)
        (folder / "bad.gif").write_bytes(b"invalid")
        references = "Compare the folders `missing` and `preview set` with `preview set/00.png`."
        attachments = ["missing.png", "../outside.png"]
        first = [row for row, _ in QP.entries(str(self.project), references, attachments)]
        self.assertEqual([row["name"] for row in first], ["00.png", "missing.png"] + ["%02d.png" % i for i in range(1, 13)])
        self.assertFalse(first[1]["available"])
        (folder / "01.png").unlink()
        second = [row for row, _ in QP.entries(str(self.project), references, attachments)]
        self.assertEqual(first[3], second[2])
        self.assertEqual(second[-1]["name"], "13.png")

    def test_read_rechecks_bytes(self):
        """Reject a shortened file or a changed signature after the opening check."""
        path = self.project / "picture.png"
        for body in (PNG[:-1], b"x" * len(PNG)):
            path.write_bytes(body)
            with patch.object(QP, "_check_picture", return_value=("image/png", len(PNG))):
                with self.assertRaisesRegex(ValueError, "picture changed during read"):
                    QP.read(str(path))


if __name__ == "__main__":
    unittest.main()
