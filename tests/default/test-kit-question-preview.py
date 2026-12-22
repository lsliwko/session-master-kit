#!/usr/bin/env python3
"""Question panel previews, with no server, browser or project state required."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
sys.dont_write_bytecode = True
sys.path.insert(0, str(KIT))
from smk.dashboard import api_panels, questions, shared


class QuestionPreview(unittest.TestCase):
	"""Test the panel payload and its disclosure controls independently of the ledger."""

	def panel(self, config, rows):
		"""Build a question panel with a specified configuration and snapshot."""
		with patch.dict(vars(shared), {"M": SimpleNamespace(CONFIG=config)}):
			return api_panels._panel_questions({"questions_detail": rows}, [])

	def test_default_and_structured_prompt(self):
		"""Four formatted lines preserve bullets and blank lines; the full prompt stays available."""
		prompt = "Choose a view\n- Keep headings\n  * Keep indentation\n\n1. Read\n(a) List\n(b) Grid"
		display = questions.question_display(prompt, True)
		row = {"id": 1, "question": prompt, "display_question": display, "default": "(a) List", "has_pictures": True, "fields": []}
		panel = self.panel({}, [row])
		self.assertEqual(panel["preview_lines"], 4)
		preview = panel["open"][0]
		self.assertEqual(preview["preview_question"], "Choose a view\n• Keep headings\n  • Keep indentation\n")
		self.assertEqual(preview["question"], prompt)
		self.assertEqual(preview["display_question"], display)
		self.assertEqual(preview["options"], ["(a) List", "(b) Grid"])
		self.assertEqual(preview["default"], "(a) List")
		self.assertTrue(preview["has_pictures"])
		self.assertNotIn("preview_question", row)

	def test_custom_limit_and_short_prompts(self):
		"""The configured limit is shared by all rows; fitting text needs no truncation."""
		rows = [{"question": "One\nTwo\nThree"}, {"question": "Short"}, {"question": "One\nTwo"}]
		panel = self.panel({"dashboard": {"question_preview_lines": 2}}, rows)
		self.assertEqual(panel["preview_lines"], 2)
		self.assertEqual([q["preview_question"] for q in panel["open"]], ["One\nTwo", "Short", "One\nTwo"])
		self.assertEqual(questions.question_preview("", 4), "")

	def test_invalid_limit(self):
		"""Unset and invalid values use the four-line default."""
		for value in (0, -1, None, True, "3", 2.5):
			with self.subTest(value=value):
				self.assertEqual(self.panel({"dashboard": {"question_preview_lines": value}}, [])["preview_lines"], 4)
		self.assertEqual(self.panel({"dashboard": "invalid"}, [])["preview_lines"], 4)

	def test_approval_choices(self):
		"""Picture approval questions retain their dedicated review controls."""
		row = {"question": "(a) first (b) second", "approval": True, "has_pictures": True}
		self.assertEqual(self.panel({}, [row])["open"][0]["options"], [])

	def test_toggle_markup(self):
		"""A native, labelled disclosure button controls only the prompt and preserves the answer entry points."""
		page = (KIT / "assets/v2/index.html").read_text(encoding="utf-8")
		panel = page.split('data-panel="questions"', 1)[1].split('data-panel="notes"', 1)[0]
		self.assertIn('x-data="questionPreview"', panel)
		self.assertIn(':id="\'question-preview-\' + q.id"', panel)
		self.assertIn(':aria-expanded="expanded" :aria-controls="\'question-preview-\' + q.id"', panel)
		self.assertIn('@click="expanded = !expanded" x-text="expanded ? \'Show less\' : \'Show more\'"', panel)
		self.assertRegex(panel, r'<button type="button"[^>]*x-show="isTruncated\(q\)"')
		self.assertIn(':class="{ \'question-preview-collapsed\': !expanded }"', panel)
		self.assertIn(':style="{ \'--question-preview-lines\': lines }"', panel)
		css = (KIT / "assets/v2/app.css").read_text(encoding="utf-8")
		self.assertIn("max-height: calc(var(--question-preview-lines) * 1lh)", css)
		self.assertIn('x-text="expanded ? (q.display_question ?? q.question) : (q.preview_question ?? q.display_question ?? q.question)"', panel)
		self.assertIn('@click="openQuestion(q.id, o)"', panel)
		self.assertIn('x-text="questionHasReply(q) ? \'Answered\' : q.turn === \'author\' ? \'Answer\' : questionState(q)"', panel)
		self.assertIn('x-show="q.has_pictures" @click.prevent="openQuestion(q.id)"', panel)
		conversation = page.split('aria-label="Conversation"', 1)[1].split('aria-label="Message"', 1)[0]
		self.assertNotIn("question-preview", conversation)
		self.assertIn('x-text="part.text"', conversation)


if __name__ == "__main__":
	unittest.main()
