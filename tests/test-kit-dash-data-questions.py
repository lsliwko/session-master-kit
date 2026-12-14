#!/usr/bin/env python3
"""Dashboard data correctness, Questions panel: a fixture with two open questions of two projects and one answered question is read
through `dashboard.py --json` and `--once`; counts, ids, projects, detail fields, task links, the cards of the page and the
`q-list` agreement are asserted with exact values, then answering and closing are followed through the dashboard.
Usage: python3 test-kit-dash-data-questions.py KIT_PROJECT_ROOT"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashfix as F  # noqa: E402

XFAIL = {}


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


def test_page_cards():
	"""One card per open question with data-project, the title, the OPEN pill, the project label and the default in the meta line."""
	html = F.page()
	cards = re.findall(r"data-kind='question' data-project='([^']*)' data-id='(\d+)'", html)
	assert sorted((int(i), p) for p, i in cards) == [(1, "fixproj"), (2, "otherproj")], cards
	assert "<b>Q1</b> · Ship it" in html and "<b>Q2</b> · Other project question" in html
	assert html.count("pill pill-idle'>OPEN") == 2, html.count("pill pill-idle'>OPEN")
	assert "Default: (a) yes" in html and "Default: (b) no" in html
	assert "<b>Q3</b>" not in html


def test_page_task_chips():
	"""Q2 shows the chips T2 and T3 and no other question has chips."""
	html = F.page()
	card = html[html.index("data-kind='question' data-project='otherproj'"):]
	card = card[:card.index("</div></div>") + 12]
	assert re.findall(r"task-chip' role='button' tabindex='0' data-kind='task' data-id='(\d+)'", card) == ["2", "3"], card[-400:]
	first = html[html.index("data-kind='question' data-project='fixproj'"):]
	first = first[:first.index("data-kind='question' data-project='otherproj'")]
	assert "task-chip" not in first


def test_page_project_filter_has_question_projects():
	"""The project filter lists the projects of questions too."""
	html = F.page()
	assert '<option value="p:otherproj">otherproj</option>' in html and '<option value="p:fixproj">fixproj</option>' in html


def test_zz_answer_and_close_follow_through():
	"""Answering Q1 and Q2 empty the panel: no cards, the empty text, and the ids stay gone in the snapshot and q-list."""
	F.cli("q-answer", 1, "a", check=True)
	F.cli("q-answer", 2, "b", check=True)
	s = F.fresh_snapshot()
	assert s["questions_detail"] == [] and s["open_questions"] == []
	html = F.fresh_page()
	assert "No open questions" in html and "data-kind='question'" not in html
	assert not re.findall(r"^Q\d+ ", F.cli("q-list")[1], flags=re.M)


def test_zz_reopen_shows_again():
	"""A reopened question is listed again with its project."""
	F.cli("q-reopen", 2, check=True)
	q = _q(F.fresh_snapshot())
	assert list(q) == [2] and q[2]["project"] == "otherproj", q


if __name__ == "__main__":
	sys.exit(F.run_tests(globals(), XFAIL))
