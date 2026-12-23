#!/usr/bin/env python3
"""Offline tests of question-picture validation, metadata and discovery."""
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)


KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.path.insert(0, str(KIT))
import platform_compat as PC

QP = tkit.load_path("question_pictures_test", Path(tkit.kit_path("question_pictures", folder=KIT)), attrs={'M': SimpleNamespace(PC=PC, P=SimpleNamespace(is_home_or_parent=lambda path: Path(path) in Path.home().parents or Path(path) == Path.home()))})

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

    def test_folder_names_attach_nothing(self):
        """Only picture files named in the text or attached are listed; no spelling of a folder name adds its pictures."""
        for name in ("docs", "preview set"):
            (self.project / name).mkdir()
            (self.project / name / "inside.png").write_bytes(PNG)
        (self.project / "named.png").write_bytes(PNG)
        for text in ("see docs/ now", "see ./docs now", "the `docs` list", 'the "preview set" list', "the 'docs/' list",
                     "open the folder docs", "the docs directory"):
            with self.subTest(text=text):
                rows = [row for row, _ in QP.entries(str(self.project), text + " and named.png", ["missing.png", "../x.png"])]
                self.assertEqual([(r["name"], r["available"]) for r in rows], [("named.png", True), ("missing.png", False)])
        rows = [row for row, _ in QP.entries(str(self.project), "docs/ and `preview set/inside.png`", [])]
        self.assertEqual([r["name"] for r in rows], ["inside.png"])

    def test_upper_case_extension_and_punctuation(self):
        """A named file is found with an upper-case extension and before a question mark, exclamation mark or colon."""
        for name in ("U.PNG", "q.png", "e.png", "c.png"):
            (self.project / name).write_bytes(PNG)
        rows = [row for row, _ in QP.entries(str(self.project), "see U.PNG and q.png? Or e.png! Then c.png: done", [])]
        self.assertEqual([r["name"] for r in rows], ["U.PNG", "q.png", "e.png", "c.png"])

    def test_recorded_pictures_without_a_name_stay(self):
        """A recorded picture that no event names or attaches is kept once; named, attached and outside paths are not taken."""
        for name in ("folder.png", "named.png", "attached.png"):
            (self.project / name).write_bytes(PNG)
        snap = [{"p": p} for p in ("folder.png", "named.png", "attached.png", "../outside.png")]
        events = [{"text": "see named.png", "snap": snap}, {"pictures": ["attached.png", "../x.png"], "snap": snap}]
        kept = QP.recorded(str(self.project), events)
        self.assertEqual(kept, [str(self.project / "folder.png")])
        rows = [row for row, _ in QP.entries(str(self.project), "see named.png", ["attached.png"], recorded=kept)]
        self.assertEqual([r["name"] for r in rows], ["named.png", "attached.png", "folder.png"])
        rows = [row for row, _ in QP.entries(str(self.project), "", ["folder.png"], recorded=kept)]
        self.assertEqual([r["name"] for r in rows], ["folder.png"])
        (self.project / "folder.png").unlink()
        self.assertEqual(list(QP.entries(str(self.project), "", [], recorded=kept)), [])
        self.assertEqual([r["name"] for r, _ in QP.entries(str(self.project), "", ["folder.png"], recorded=kept)], ["folder.png"])

    def test_read_rechecks_bytes(self):
        """Reject a shortened file or a changed signature after the opening check."""
        path = self.project / "picture.png"
        for body in (PNG[:-1], b"x" * len(PNG)):
            path.write_bytes(body)
            with patch.object(QP, "_check_picture", return_value=("image/png", len(PNG))):
                with self.assertRaisesRegex(ValueError, "picture changed during read"):
                    QP.read(str(path))


class QuestionRounds(unittest.TestCase):
    """Split resolved pictures into new and earlier ones from recorded events."""

    def setUp(self):
        """One project folder with three pictures."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = str(Path(temp.name).resolve())
        for name, extra in (("a.png", b""), ("b.png", b"b"), ("c.png", b"c")):
            Path(self.project, name).write_bytes(PNG + extra)
        self.found = [(row, path) for row, path in QP.entries(self.project, "", ["a.png", "b.png", "c.png"])]
        self.addCleanup(QP._roots.cache_clear)

    def run_split(self, events, epoch=lambda ts: None):
        """Names of the new and the earlier pictures."""
        new, earlier, number = QP.split(self.project, self.found, events, epoch)
        return [r["name"] for r in new], [r["name"] for r in earlier], number

    def snap(self, *names):
        """Recorded state of the named pictures."""
        return QP.snapshot(self.project, "", list(names))

    def test_no_events_and_no_author_message(self):
        """Everything is new before the first answer and when no event is known."""
        self.assertEqual(self.run_split([]), (["a.png", "b.png", "c.png"], [], 1))
        self.assertEqual(self.run_split([{"event": "add"}, {"event": "reply"}])[:2], (["a.png", "b.png", "c.png"], []))

    def test_recorded_state_decides(self):
        """Only content absent from the baseline state is new; a newer master run moves the baseline."""
        events = [{"event": "add"}, {"event": "answer", "snap": self.snap("a.png", "b.png")}, {"event": "reopen"}]
        self.assertEqual(self.run_split(events), (["c.png"], ["a.png", "b.png"], 2))
        events += [{"event": "answer", "snap": self.snap("a.png", "b.png", "c.png")}, {"event": "reopen"}, {"event": "reply"}]
        self.assertEqual(self.run_split(events), ([], ["a.png", "b.png", "c.png"], 3))
        Path(self.project, "a.png").write_bytes(PNG + b"changed")
        self.assertEqual(self.run_split(events)[:2], (["a.png"], ["b.png", "c.png"]))

    def test_answered_round_stays_and_rounds_are_numbered(self):
        """A trailing author message does not change which master run is the newest one."""
        events = [{"event": "add"}, {"event": "answer", "snap": self.snap("a.png")}, {"event": "reopen"},
                  {"event": "followup", "snap": self.snap("a.png", "b.png", "c.png")}]
        new, earlier, number = self.run_split(events)
        self.assertEqual((new, earlier, number), (["b.png", "c.png"], ["a.png"], 2))

    def test_explicit_names_and_missing_files(self):
        """Explicit pictures after the baseline are new; unavailable ones are never new unless named."""
        snap = self.snap("a.png", "b.png", "c.png")
        events = [{"event": "add"}, {"event": "answer", "snap": snap}, {"event": "reopen", "pictures": [str(Path(self.project, "b.png")), 5, "../x.png"]}]
        self.assertEqual(self.run_split(events)[:2], (["b.png"], ["a.png", "c.png"]))
        Path(self.project, "c.png").unlink()
        found = list(QP.entries(self.project, "", ["a.png", "b.png", "c.png"]))
        new, earlier, _ = QP.split(self.project, found, events[:2] + [{"event": "reply"}], lambda ts: None)
        self.assertEqual(([r["name"] for r in new], [r["name"] for r in earlier]), ([], ["a.png", "b.png", "c.png"]))

    def test_file_time_fallback(self):
        """Without a recorded state the modification time against the baseline time decides."""
        old = time.time() - 1000
        for name in ("a.png", "b.png"):
            os.utime(Path(self.project, name), (old, old))
        events = [{"event": "add"}, {"event": "answer", "ts": "T"}, {"event": "reopen"}]
        self.assertEqual(self.run_split(events, lambda ts: time.time() - 500)[:2], (["c.png"], ["a.png", "b.png"]))
        self.assertEqual(self.run_split(events)[:2], (["a.png", "b.png", "c.png"], []), "unknown time: all new")

    def test_snapshot_records_path_size_and_hash(self):
        """Snapshots hold project-relative paths, sizes and content hashes, and skip missing files."""
        rows = QP.snapshot(self.project, "see a.png and gone.png", ["b.png"])
        self.assertEqual([r["p"] for r in rows], ["a.png", "b.png"])
        self.assertTrue(all(r["s"] > 8 and len(r["h"]) == 20 for r in rows))
        self.assertIsNone(QP._content_id(str(Path(self.project, "gone.png"))))
        self.assertEqual(QP._relative(self.project, "/elsewhere/x.png"), "/elsewhere/x.png")


if __name__ == "__main__":
    unittest.main()
