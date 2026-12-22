#!/usr/bin/env python3
"""Dashboard data correctness, Questions panel: a fixture with two open questions of two projects and one answered question is read
through `dashboard.py --json` and `/api/v2`; counts, ids, projects, detail fields, task links, the API cards and the
`q-list` agreement are asserted with exact values, then answering and closing are followed through the dashboard.
Usage: python3 test-kit-dash-data-questions.py KIT_PROJECT_ROOT"""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dashfix as F  # noqa: E402

XFAIL = {}
_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII=")
_GIF = base64.b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAA=")


def _picture(question, index, headers=None, suffix=""):
	"""Fetch the actual picture response, keeping its bytes and headers."""
	return F.request("/api/v2/questions/%s/pictures/%s%s" % (question, index, suffix), headers)


def _question(title, text, *options):
	"""Add a fixture question and return its assigned id."""
	_, out = F.cli("q-add", "--title", title, *options, text, check=True)
	return int(re.search(r"added Q(\d+)", out).group(1))


def _q(snap):
	"""Question details of SNAP by id."""
	return {q["id"]: q for q in snap["questions_detail"]}


def test_open_questions_count_and_ids():
	"""Two open questions (Q1, Q2); the answered Q3 is not listed; the plain list agrees with the detail list."""
	s = F.snapshot()
	assert sorted(_q(s)) == [1, 2], sorted(_q(s))
	assert s["open_questions"] == ["Q1 | Ship it", "Q2 | Other project question"], s["open_questions"]


def test_projects():
	"""A question without a Project field belongs to the project folder; Q2 carries its own project."""
	q = _q(F.snapshot())
	assert (q[1]["project"], q[2]["project"]) == ("fixproj", "otherproj")


def test_detail_fields():
	"""Title, question text, default, status, board and where of each card."""
	q = _q(F.snapshot())
	assert q[1]["title"] == "Ship it" and q[1]["question"] == "Ship? (a) yes (b) no"
	assert q[1]["default"] == "(a) yes" and q[2]["default"] == "(b) no"
	assert q[1]["status"] == "open" and q[2]["status"] == "open"
	assert q[1]["board"] == "-" and q[1]["where"] == "-"
	assert q[1]["asked"].startswith(F.datetime.date.today().isoformat()), q[1]["asked"]


def test_task_links():
	"""`--task 2,3` becomes the task chips T2 T3; a question without tasks has none."""
	q = _q(F.snapshot())
	assert q[2]["tasks"] == [2, 3] and q[1]["tasks"] == []


def test_fields_list_in_file_order():
	"""The fields list keeps the key order of the entry and has no empty keys."""
	q = _q(F.snapshot())
	keys = [f["key"] for f in q[2]["fields"]]
	assert keys[0] == "Project" and "Question" in keys and "Default (OK =)" in keys and "Status" in keys, keys
	assert all(k for k in keys)


def test_q_list_matches():
	"""`q-list` shows exactly Q1 and Q2."""
	rc, out = F.cli("q-list")
	assert sorted(int(m) for m in re.findall(r"^Q(\d+) ", out, flags=re.M)) == [1, 2], out[:300]


def test_api_cards():
	"""/api/v2/panels/questions lists one entry per open question with its project, title, open status and default; Q3 is not listed."""
	rows = F.api("/panels/questions")["open"]
	assert sorted((r["id"], r["project"]) for r in rows) == [(1, "fixproj"), (2, "otherproj")], rows
	assert [r["title"] for r in rows] == ["Ship it", "Other project question"], rows
	assert [r["status"] for r in rows] == ["open", "open"] and [r["default"] for r in rows] == ["(a) yes", "(b) no"], rows


def test_api_task_chips():
	"""Q2 carries the task links 2 and 3 in the API and no other question has any."""
	by_id = {r["id"]: r for r in F.api("/panels/questions")["open"]}
	assert by_id[2]["tasks"] == [2, 3] and by_id[1]["tasks"] == [], by_id


def test_zz_answer_and_close_follow_through():
	"""Answering Q1 and Q2 empty the panel: no cards, the empty text, and the ids stay gone in the snapshot and q-list."""
	F.cli("q-answer", 1, "a", check=True)
	F.cli("q-answer", 2, "b", check=True)
	s = F.fresh_snapshot()
	assert s["questions_detail"] == [] and s["open_questions"] == []
	assert F.api("/panels/questions", fresh=True)["open"] == []
	assert not re.findall(r"^Q\d+ ", F.cli("q-list")[1], flags=re.M)


def test_zz_reopen_shows_again():
	"""A reopened question is listed again with its project."""
	F.cli("q-reopen", 2, check=True)
	q = _q(F.fresh_snapshot())
	assert list(q) == [2] and q[2]["project"] == "otherproj", q


def test_zzz_attach_and_display_pictures():
	"""Repeated attachments are saved, named by the CLI and listed with safe dialog metadata."""
	project = Path(F.PROJ)
	(project / "First picture.png").write_bytes(_PNG)
	(project / "second.gif").write_bytes(_GIF)
	qid = _question("Picture review", "Which version works?", "--picture", "First picture.png", "--picture", "second.gif")
	_, out = F.cli("q-show", qid, check=True)
	assert "First picture.png" in out and "second.gif" in out
	_, out = F.cli("q-list", check=True)
	assert "pictures: First picture.png, second.gif" in out
	assert _q(F.fresh_snapshot())[qid]["has_pictures"] is True
	detail = F.api("/questions/%d" % qid)
	assert detail["pictures"] == [
		{"index": 0, "name": "First picture.png", "available": True, "width": 1, "height": 1, "new": True, "round": 1},
		{"index": 1, "name": "second.gif", "available": True, "width": 1, "height": 1, "new": True, "round": 1},
	], detail
	assert all(f["key"] != "Pictures" for f in detail["fields"])
	assert F.PROJ not in json.dumps(detail)
	status, headers, data = _picture("Q%d" % qid, 0)
	assert (status, data) == (200, _PNG)
	assert headers["Content-Type"] == "image/png" and headers["X-Content-Type-Options"] == "nosniff"
	assert headers["Cache-Control"] == "no-store" and headers["Cross-Origin-Resource-Policy"] == "same-origin"
	assert _picture(qid, 1)[1]["Content-Type"] == "image/gif"


def test_zzz_bad_attachments_write_nothing():
	"""Missing, non-picture and oversized files give clear errors before saving a question."""
	project = Path(F.PROJ)
	(project / "good.png").write_bytes(_PNG)
	(project / "wrong.png").write_text("<html>wrong</html>", encoding="utf-8")
	with (project / "large.png").open("wb") as f:
		f.write(_PNG)
		f.truncate(64 * 1024 * 1024 + 1)
	ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
	before = ledger.read_bytes()
	for name, expected in (("missing.png", "does not exist"), ("wrong.png", "contents"), ("large.png", "64 MB")):
		rc, out = F.cli("q-add", "--title", "Invalid", "--picture", "good.png", "--picture", name, "Check this.")
		assert rc and "--picture" in out and name in out and expected in out, out
	assert before == ledger.read_bytes()


def test_zzz_detect_existing_text_paths():
	"""Absolute, home and project-relative paths resolve, including continuation lines and quoted spaces."""
	project = Path(F.PROJ)
	desktop = Path(F.ENV["HOME"]) / "Desktop"
	desktop.mkdir()
	(desktop / "home.png").write_bytes(_PNG)
	(project / "absolute.png").write_bytes(_PNG)
	(project / "with spaces.png").write_bytes(_PNG)
	(project / "previews").mkdir()
	(project / "previews" / "folder.png").write_bytes(_PNG)
	older = ("Review %s, then ~/Desktop/home.png.\nCompare [this](missing.png) with `with spaces.png` and the folder previews." %
	         (project / "absolute.png").as_posix())
	qid = _question("Text references", older)
	pictures = F.api("/questions/%d" % qid)["pictures"]
	assert [p["name"] for p in pictures] == ["absolute.png", "home.png", "with spaces.png", "folder.png"], pictures
	assert all(_picture(qid, p["index"])[2] == _PNG for p in pictures)


def test_zzz_directory_pictures_are_sorted_bounded_and_stable():
	"""Read up to twelve matching files; a deleted index cannot address its neighbour."""
	folder = Path(F.PROJ) / "image set"
	folder.mkdir()
	for i in range(14):
		(folder / ("%02d.png" % i)).write_bytes(_PNG)
	(folder / "00.gif").write_text("not a picture", encoding="utf-8")
	qid = _question("Folder references", "Review the folder `image set`.")
	pictures = F.api("/questions/%d" % qid)["pictures"]
	assert [p["name"] for p in pictures] == ["%02d.png" % i for i in range(12)], pictures
	(folder / "00.png").unlink()
	assert _picture(qid, pictures[0]["index"])[0] == 404
	assert _picture(qid, pictures[1]["index"])[2] == _PNG
	assert F.api("/questions/%d" % qid)["pictures"][0] == pictures[1]


def test_zzz_late_attachment_survives_answer():
	"""q-note attaches to an open question; answered detail and attachment loads still work."""
	(Path(F.PROJ) / "later.png").write_bytes(_PNG)
	(Path(F.PROJ) / "earlier.gif").write_bytes(_GIF)
	qid = _question("Later attachment", "Add a preview to compare with earlier.gif.")
	earlier = F.api("/questions/%d" % qid)["pictures"][0]
	F.cli("q-note", qid, "--picture", "later.png", check=True)
	F.cli("q-answer", qid, "Looks good", check=True)
	rc, out = F.cli("q-note", qid, "--picture", "later.png")
	assert rc and "is not open" in out, out
	detail = F.api("/questions/%d" % qid)
	assert detail["open"] is False and detail["pictures"][0] == earlier, detail
	later = detail["pictures"][1]
	assert later["name"] == "later.png" and _picture(qid, later["index"])[2] == _PNG
	(Path(F.PROJ) / "later.png").unlink()
	status, _, data = _picture(qid, later["index"])
	assert status == 404 and "no longer exists" in json.loads(data)["error"]["message"]
	assert F.api("/questions/%d" % qid)["pictures"] == [earlier, {"index": later["index"], "name": "later.png", "available": False, "new": True, "round": 1}]


def test_zzz_q_picture():
	"""Append validated paths to the same open question without an inbox post or a new approval choice."""
	project = Path(F.PROJ)
	for name, body in (("choice.png", _PNG), ("detail one.png", _PNG), ("detail two.gif", _GIF)):
		(project / name).write_bytes(body)
	qid = _question("More detail", "Approve this layout?", "--approval", "--picture", "choice.png")
	ledger = Path(F.ENV["MASTER_LEDGER_FILE"])
	inbox = Path(F.STATE) / "master-inbox.jsonl"
	before = ledger.read_bytes()
	inbox_before = inbox.read_bytes() if inbox.exists() else None
	rc, out = F.cli("q-picture", qid, "detail one.png", "missing.png")
	assert rc and "missing.png" in out and before == ledger.read_bytes(), out
	rc, out = F.cli("q-picture", 3, "detail one.png")
	assert rc and "Q3 is not open" in out and before == ledger.read_bytes(), out

	F.cli("q-picture", "Q%d" % qid, "detail one.png", "detail two.gif", "detail one.png", check=True)
	_, out = F.cli("q-show", qid, check=True)
	assert "Pictures: A choice.png, detail one.png, detail two.gif" in out, out
	revision = json.loads(ledger.read_bytes()[len(before):])
	assert revision["op"] == "picture" and any(key.startswith(f"Q{qid}/picture/") for key in revision["put"]), revision
	assert (inbox.read_bytes() if inbox.exists() else None) == inbox_before
	detail = F.api("/questions/%d" % qid)
	assert (detail["id"], detail["open"], detail["revision"]) == (qid, True, 1), detail
	assert [(p["name"], p.get("option")) for p in detail["pictures"]] == [
		("choice.png", "A"), ("detail one.png", None), ("detail two.gif", None),
	], detail


def test_zzz_legacy_markdown_and_import_keep_pictures():
	"""Import the multiline picture reference before attaching a second picture."""
	project = Path(F.PROJ)
	(project / "legacy.png").write_bytes(_PNG)
	(project / "attached.gif").write_bytes(_GIF)
	legacy_q = Path(F.DOCS) / "legacy-q.md"
	legacy_l = Path(F.DOCS) / "legacy.jsonl"
	legacy_q.write_text("# Questions\n\n## Open\n\n### Q1 | Review\n- Question: Compare layouts.\n  See legacy.png.\n- Status: open\n\n## Answered\n",
	                    encoding="utf-8")
	env = dict(F.ENV, MASTER_QUESTIONS_FILE=str(legacy_q), MASTER_LEDGER_FILE=str(legacy_l),
	           MASTER_TASKS_FILE=str(Path(F.DOCS) / "legacy-t.md"))

	def cli(*args):
		"""Run a command against the separate legacy view and ledger."""
		result = subprocess.run([sys.executable, "-I", F.MASTER, *args], env=env, cwd=project,
		                        capture_output=True, encoding="utf-8", timeout=10)
		assert result.returncode == 0, result.stderr
		return result.stdout

	cli("ledger-import")
	assert "Pictures: legacy.png" in cli("q-show", "1")
	cli("q-note", "1", "--picture", "attached.gif")
	assert "Pictures: legacy.png, attached.gif" in cli("q-show", "1")
	cli("ledger-import")
	assert legacy_l.is_file()
	assert "Pictures: legacy.png, attached.gif" in cli("q-show", "1")


def test_zzz_picture_request_guards():
	"""Files outside scope, forged index/path, wrong format and bad Host cannot serve bytes."""
	project = Path(F.PROJ)
	outside = project.parent / "outside.png"
	outside.write_bytes(_PNG)
	(project / "bad.svg").write_text("<svg/>", encoding="utf-8")
	(project / "fake.png").write_text("<html/>", encoding="utf-8")
	(project / "allowed.png").write_bytes(_PNG)
	qid = _question("Untrusted references", "Review ../outside.png %s bad.svg fake.png" % outside.as_posix())
	assert F.api("/questions/%d" % qid)["pictures"] == []
	assert _picture(qid, 0)[0] == 404
	qid = _question("Allowed picture", "Review the attachment.", "--picture", "allowed.png")
	assert _picture(qid, 99)[0] == _picture(qid, "%2e%2e")[0] == 404
	assert _picture(qid, 0, suffix="?path=allowed.png")[0] == 404
	assert _picture(qid, 0, headers={"Host": "invalid.example"})[0] == 403
	(project / "allowed.png").write_bytes(b"<html/>")
	assert _picture(qid, 0)[0] == 404


def test_zzz_picture_symlinks_and_hardlinks_are_rejected():
	"""Replacing a file or a parent with a link leaves its previous index unavailable."""
	project = Path(F.PROJ)
	outside = project.parent / "outside"
	outside.mkdir()
	(outside / "target.png").write_bytes(_PNG)
	folder = project / "local"
	folder.mkdir()
	path = folder / "target.png"
	path.write_bytes(_PNG)
	qid = _question("Link guard", "Review the attachment.", "--picture", "local/target.png")
	path.unlink()
	os.link(outside / "target.png", path)
	assert _picture(qid, 0)[0] == 404
	path.unlink()
	try:
		path.symlink_to(outside / "target.png")
	except (NotImplementedError, OSError) as ex:
		print("SKIP symlink fixture unavailable: %s" % ex)
		return
	assert _picture(qid, 0)[0] == 404
	path.unlink()
	folder.rmdir()
	folder.symlink_to(outside, target_is_directory=True)
	assert _picture(qid, 0)[0] == 404


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
