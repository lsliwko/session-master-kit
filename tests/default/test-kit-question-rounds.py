#!/usr/bin/env python3
"""Question pictures by round: only pictures new since the author's latest earlier answer are shown, earlier ones are counted.
Uses the fixture project with real CLI processes and the dashboard API.
Usage: python3 test-kit-question-rounds.py KIT_PROJECT_ROOT"""
import base64
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import dashfix as F  # noqa: E402

XFAIL = {}
_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII=")
_GIF = base64.b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAA=")
_GIF2 = base64.b64decode("R0lGODlhAQABAAAAACwAAAAAAQABAAAA")
LEDGER = F.ENV["MASTER_LEDGER_FILE"]
F.build()
os.environ.update(F.ENV)


def _pic(name, body=_PNG, age=None):
	"""Write a picture into the fixture project; AGE seconds in the past sets its modification time."""
	path = Path(F.PROJ) / name
	path.write_bytes(body)
	if age is not None:
		stamp = time.time() - age
		os.utime(path, (stamp, stamp))
	return name


def _add(title, *pictures):
	"""Add a question with pictures and return its number."""
	opts = [x for p in pictures for x in ("--picture", p)]
	_, out = F.cli("q-add", "--title", title, *opts, "Which one?", check=True)
	return int(re.search(r"added Q(\d+)", out).group(1))


def _view(n):
	"""(names of the shown pictures, names of the earlier ones, detail)."""
	d = F.api("/questions/%d" % n)
	return [p["name"] for p in d["pictures"]], [p["name"] for p in d["earlier_pictures"]], d


def _events(n):
	"""Ledger events of question N."""
	rows = lf.facts(LEDGER)
	return [r for r in rows if r.get("kind") == "q" and str(r.get("id")) == str(n)]


def test_first_round_shows_all():
	"""Round one: every picture is new, nothing is listed as earlier, and the event carries a recorded state."""
	a, b = _pic("r1-a.png"), _pic("r1-b.gif", _GIF)
	n = _add("Round one", a, b)
	shown, earlier, d = _view(n)
	assert shown == [a, b] and earlier == [] and d["earlier_picture_count"] == 0, d
	assert all(p["new"] is True and p["round"] == 1 for p in d["pictures"]), d["pictures"]
	snap = _events(n)[0]["snap"]
	assert sorted(r["p"] for r in snap) == [a, b] and all(r["s"] and len(r["h"]) == 20 for r in snap), snap


def test_second_round_new_and_old():
	"""After an answer a reopen with one new picture shows only that one; the old ones are behind the count."""
	a, b, c = _pic("r2-a.png"), _pic("r2-b.gif", _GIF), _pic("r2-c.png", _PNG + b"c")
	n = _add("Round two", a, b)
	F.cli("q-answer", n, "ok", check=True)
	shown, earlier, d = _view(n)
	assert (shown, earlier) == ([a, b], []), "no new master message: the answered round stays visible"
	F.cli("q-reopen", n, "--picture", c, "Again?", check=True)
	shown, earlier, d = _view(n)
	assert shown == [c] and earlier == [a, b] and d["earlier_picture_count"] == 2, d
	assert d["pictures"][0]["round"] == 2 and d["has_pictures"] is True
	assert all(p["new"] is False for p in d["earlier_pictures"])
	assert F.PROJ not in json.dumps(d)
	# earlier pictures stay addressable by index
	assert F.request("/api/v2/questions/%d/pictures/%d" % (n, d["earlier_pictures"][0]["index"]))[0] == 200


def test_second_round_without_new_pictures():
	"""A follow-up round with no new picture shows none, only the earlier count."""
	a, b = _pic("r3-a.png"), _pic("r3-b.gif", _GIF)
	n = _add("Round three", a, b)
	F.cli("q-answer", n, "ok", check=True)
	F.cli("q-reopen", n, "Once more?", check=True)
	shown, earlier, d = _view(n)
	assert shown == [] and earlier == [a, b] and d["earlier_picture_count"] == 2 and d["has_pictures"] is True, d


def test_answer_after_new_round_keeps_that_round():
	"""The round the author answered stays visible until the next master message."""
	a, c = _pic("r4-a.png"), _pic("r4-c.png", _PNG + b"x")
	n = _add("Round four", a)
	F.cli("q-answer", n, "ok", check=True)
	F.cli("q-reopen", n, "--picture", c, "Again?", check=True)
	F.cli("q-answer", n, "fine", check=True)
	shown, earlier, _ = _view(n)
	assert (shown, earlier) == ([c], [a])


def test_overwritten_is_new_touched_is_not():
	"""Same name with new content counts as new; a touched file with equal content does not."""
	a, b = _pic("r5-a.png", age=5000), _pic("r5-b.gif", _GIF, age=5000)
	n = _add("Round five", a, b)
	F.cli("q-answer", n, "ok", check=True)
	_pic(a, _PNG + b"changed")
	_pic(b, _GIF)	# rewritten with equal content: new modification time only
	F.cli("q-reopen", n, "Again?", check=True)
	shown, earlier, _ = _view(n)
	assert (shown, earlier) == ([a], [b])


def test_explicit_picture_counts_as_new():
	"""A picture named again in the reopen is new even when its content is unchanged; q-note pictures after the answer too."""
	a, b, c = _pic("r6-a.png"), _pic("r6-b.gif", _GIF), _pic("r6-c.png", _PNG + b"n")
	n = _add("Round six", a, b)
	F.cli("q-answer", n, "ok", check=True)
	F.cli("q-reopen", n, "--picture", a, "Look again", check=True)
	shown, earlier, _ = _view(n)
	assert (shown, earlier) == ([a], [b])
	F.cli("q-note", n, "--picture", c, check=True)
	shown, earlier, _ = _view(n)
	assert (shown, earlier) == ([a, c], [b])


def test_edit_and_reply_pictures():
	"""q-edit (--add-picture) and q-reply take --picture, record it in the event and in the question's pictures."""
	a, b = _pic("r7-a.png"), _pic("r7-b.gif", _GIF)
	n = _add("Round seven", a)
	F.cli("q-edit", n, "--add-picture", b, check=True)
	ev = _events(n)[-1]
	assert ev["event"] == "edit" and [Path(p).name for p in ev["pictures"]] == [b] and "snap" in ev, ev
	assert _view(n)[0] == [a, b]
	rc, out = F.cli("q-reply", n, "--picture", "missing-file.png", "text")
	assert rc and "--picture" in out, out
	F.cli("q-answer", n, "ok", check=True)
	rc, out = F.cli("q-reopen", n, "--picture", "missing-file.png", "text")
	assert rc and "--picture" in out, out


def test_author_chat_reply_pictures():
	"""A master reply in an author-started chat takes --picture: the picture is new in that round."""
	a = _pic("r10-a.png")
	_, out = F.ask("Please show me a picture")
	n = int(re.search(r"Q(\d+) saved", out).group(1))
	F.cli("q-reply", n, "--project", "fixproj", "--picture", a, "Here it is", check=True)
	ev = _events(n)[-1]
	assert ev["event"] == "reply" and [Path(p).name for p in ev["pictures"]] == [a] and "snap" in ev, ev
	assert _view(n)[0] == [a]


def test_legacy_events_fall_back_to_file_time():
	"""Without recorded states the file time against the baseline answer decides; missing files are skipped quietly."""
	old, fresh = _pic("r8-old.png", age=7200), _pic("r8-gone.gif", _GIF, age=7200)
	n = _add("Round eight", old, fresh)
	F.cli("q-answer", n, "ok", check=True)
	newer = _pic("r8-new.png", _PNG + b"n")
	F.cli("q-reopen", n, "--picture", "r8-old.png", "Again?", check=True)
	rows = [json.loads(line) for line in Path(LEDGER).read_text().splitlines() if line.strip()]
	for row in rows:
		for key, turn in row["put"].items():
			if key.startswith(f"Q{n}/"):
				turn.pop("snap", None)
				if turn.get("turn") == "reopen":
					turn.pop("pictures", None)
	F.write_jsonl(LEDGER, rows)	# also drops the ledger database: the rewritten file is accepted as it is
	(Path(F.PROJ) / "r8-gone.gif").unlink()
	_pic("r8-note.png", _PNG + b"later")
	F.cli("q-note", n, "--picture", "r8-note.png", check=True)
	shown, earlier, _ = _view(n)
	assert "r8-note.png" in shown and "r8-old.png" not in shown, (shown, earlier)
	assert "r8-gone.gif" not in shown, (shown, earlier)
	assert newer not in shown + earlier


def test_no_baseline_and_approval():
	"""Approval questions keep every option visible; a question without an author message shows everything."""
	a, b = _pic("r9-a.png"), _pic("r9-b.gif", _GIF)
	_, out = F.cli("q-add", "--title", "Approve", "--approval", "--picture", a, "--picture", b, "Pick one.", check=True)
	n = int(re.search(r"added Q(\d+)", out).group(1))
	shown, earlier, d = _view(n)
	assert shown == [a, b] and earlier == [] and [p["option"] for p in d["pictures"]] == ["A", "B"], d


def test_edit_replaces_and_adds_pictures():
	"""q-edit --picture replaces, --add-picture adds; the history keeps the old pictures and the edited ones are the newest."""
	a, b, c = _pic("r11-a.png"), _pic("r11-b.gif", _GIF), _pic("r11-c.png", _PNG + b"c")
	n = _add("Round eleven", a, b)
	F.cli("q-edit", n, "--picture", c, "--text", "Which one now? (a) c", check=True)
	ev = _events(n)[-1]
	assert ev["event"] == "edit" and ev["replace_pictures"] and [Path(p).name for p in ev["pictures"]] == [c], ev
	assert [Path(p).name for p in _events(n)[0]["pictures"]] == [a, b]
	shown, earlier, _ = _view(n)
	assert shown == [c] and a not in shown + earlier and b not in shown + earlier, (shown, earlier)
	F.cli("q-edit", n, "--add-picture", a, check=True)
	assert sorted(_view(n)[0]) == sorted([a, c])
	F.cli("q-edit", n, "--picture", b, "--add-picture", a, check=True)
	assert sorted(_view(n)[0]) == sorted([a, b])
	F.cli("q-edit", n, "--picture", a, check=True)
	assert _view(n)[0] == [a]
	_, out = F.cli("q-history", n, check=True)
	assert "edit" in out.lower(), out


def test_edit_pictures_missing_file_and_answered():
	"""A missing file stops q-edit before anything is written; an answered question is refused as before."""
	a = _pic("r12-a.png")
	n = _add("Round twelve", a)
	count = len(_events(n))
	for flag in ("--picture", "--add-picture"):
		rc, out = F.cli("q-edit", n, flag, "missing-file.png")
		assert rc, out
	assert len(_events(n)) == count and _view(n)[0] == [a]
	F.cli("q-answer", n, "ok", check=True)
	rc, out = F.cli("q-edit", n, "--picture", a)
	assert rc, out


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
