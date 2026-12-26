"""Dashboard presentation items: question links and Markdown previews, the reopen warning of q-write, and the page's markup and styles."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ledger_fixture as lf
import dashfix as F
from dash_request import Client

ASSETS = Path(F.SRC) / "session-master-kit" / "assets" / "v2"
PAGE, APP, CSS = ((ASSETS / name).read_text(encoding="utf-8") for name in ("index.html", "app.js", "app.css"))


def panel(name, until):
	"""Return the page markup of one panel, up to the given marker."""
	return PAGE[PAGE.index('data-panel="%s"' % name):PAGE.index(until)]


class Links(unittest.TestCase):
	"""Tests for links and Markdown previews in question messages."""
	@classmethod
	def setUpClass(cls):
		"""Build a project with Markdown files, links and two added projects in the home folder."""
		shutil.copytree(Path(F.SRC) / "session-master-kit", F.KIT, ignore=shutil.ignore_patterns("__pycache__", ".state", "plugins"))
		project = Path(F.PROJ).resolve()
		home = Path(F.ENV["HOME"])
		home.mkdir()
		(project / "docs").mkdir()
		(project / "docs" / "note.md").write_text("# Note\n", encoding="utf-8")
		(project / "docs" / "plain.txt").write_text("plain", encoding="utf-8")
		(home / "away.md").write_text("away", encoding="utf-8")
		(home / "upper.MD").write_text("upper", encoding="utf-8")
		(home / "away.txt").write_text("away text", encoding="utf-8")
		cls.links_supported = hasattr(os, "symlink")
		if cls.links_supported:
			(project / "docs" / "way.md").symlink_to(home / "away.txt")
			(project / "docs" / "way.txt").symlink_to(home / "away.md")
		# Two added projects in the user's home; one is registered through a link.
		cls.more = ["~/two/note.md", "~/linked/note.md"] if cls.links_supported else ["~/two/note.md"]
		for folder in ("two", "real"):
			(home / folder).mkdir()
			(home / folder / "note.md").write_text(folder, encoding="utf-8")
		registered = {"two": {"folder": str(home / "two")}}
		if cls.links_supported:
			(home / "linked").symlink_to(home / "real", target_is_directory=True)
			registered["three"] = {"folder": str(home / "linked")}
		(Path(F.KIT) / "session-master-config.json").write_text(json.dumps({"projects": registered}), encoding="utf-8")
		cls.text = ("See docs/note.md, docs/plain.txt, ~/away.md, ~/upper.MD, ~/away.txt, docs/way.md and docs/way.txt. "
		            "Web: https://example.invalid/a.html. Named [guide](HTTP://example.invalid/g) (a) yes (b) no. "
		            + " and ".join(cls.more))
		lf.append(F.ENV["MASTER_LEDGER_FILE"], {"kind": "q", "id": 1, "event": "ask", "text": cls.text},
		          {"kind": "q", "id": 2, "event": "ask", "text": "https://example.invalid/first [keep (a) or (b)](https://example.invalid/x) https://example.invalid/last\n(a) yes (b) no"})
		isolated = patch.dict(os.environ, F.ENV)
		isolated.start()
		cls.addClassCleanup(isolated.stop)
		cls.client = Client(F.KIT)

	def module(self):
		"""Return the dashboard's question path module."""
		from smk.dashboard import shared
		return shared.submod("question_paths")

	def preview(self, reference):
		"""Return the status and body of a referenced file preview."""
		status, _, body = self.client.request("GET", "/api/v2/questions/1/file?" + urlencode({"reference": reference}))
		return status, body

	def test_web_addresses_are_links_with_the_text_around_them(self):
		"""Web addresses in a message become links and the text around them stays."""
		_, _, raw = self.client.request("GET", "/api/v2/questions/1")
		parts = json.loads(raw)["data"]["messages"][0]["parts"]
		self.assertEqual([(p["text"], p["url"]) for p in parts if "url" in p],
		                 [("https://example.invalid/a.html", "https://example.invalid/a.html"), ("guide", "HTTP://example.invalid/g")])
		text = "".join(p["text"] for p in parts)
		self.assertIn("Web: https://example.invalid/a.html. Named guide", text)
		self.assertNotIn("•", text)

	def parts(self, number):
		"""Return the text parts of a question's first message."""
		_, _, raw = self.client.request("GET", "/api/v2/questions/%d" % number)
		return json.loads(raw)["data"]["messages"][0]["parts"]

	def test_addresses_and_their_labels_are_exact_parts(self):
		"""Bare and labelled addresses become exact link parts."""
		parts = self.parts(2)
		self.assertEqual(parts[:4], [{"text": "https://example.invalid/first", "url": "https://example.invalid/first"}, {"text": " "},
		                             {"text": "keep (a) or (b)", "url": "https://example.invalid/x"}, {"text": " "}])
		self.assertEqual(parts[4], {"text": "https://example.invalid/last", "url": "https://example.invalid/last"})

	def test_the_whole_address_is_the_link(self):
		"""Punctuation inside an address stays in the link, and punctuation around it does not."""
		paths = self.module().QuestionPaths(F.PROJ)

		def urls(text):
			"""Check that the parts keep the text and return the linked addresses."""
			parts = paths.parts(text, {})
			self.assertEqual("".join(p["text"] for p in parts), text)
			return [p["url"] for p in parts if "url" in p]

		for url in ("https://en.wikipedia.org/wiki/Python_(language)", "https://x.invalid/a?ids=1,2,3", "https://x.invalid/a;v=2",
		            "https://x.invalid/p?a[0]=1", "https://x.invalid/o'neil", "http://x.invalid/a_{b}", "HTTPS://X.invalid/A"):
			self.assertEqual(urls(url), [url])
			self.assertEqual(urls("Read %s, then answer." % url), [url])
		plain = "https://x.invalid/a"
		for text in ("(%s)", "[%s]", "{%s}", "<%s>", "**%s**", "'%s'", '"%s"', "`%s`", "%s...", "%s?!", "%s:", "%s;", "(see %s).", "`curl %s` now", '"open %s" now', '"see %s." now', "`open %s, then` go"):
			self.assertEqual(urls(text % plain), [plain], text)
		for text in ("“%s”", "‘%s’", "«%s»", "%s…", "%s–", "%s—", '%s"x', "%s`x"):
			self.assertEqual(urls(text % plain), [plain], text)
		self.assertEqual(urls("`%s %s/b`" % (plain, plain)), [plain, plain + "/b"])
		self.assertEqual(urls("(https://x.invalid/a_(b))"), ["https://x.invalid/a_(b)"])
		self.assertEqual(urls("docs/note.md,https://x.invalid/a"), [plain])
		self.assertEqual([p.get("reference") for p in paths.parts('"%s" and "docs/plain.txt"' % plain, {}) if "reference" in p], ["docs/plain.txt"])
		for text in ("ftp://x.invalid/a", "javascript:alert(1)", "file:///nowhere/a", "www.example.invalid/a", "[go](javascript:alert)"):
			self.assertEqual(urls(text), [], text)

	def test_a_named_address_is_not_decoded(self):
		"""An address given in Markdown keeps its percent escapes."""
		references = self.module().references
		for url in ("https://x.invalid/a%20b%2Fc", "HTTP://x.invalid/a%3F"):
			self.assertEqual([r[3] for r in references("[g](%s)" % url)], [url])

	def test_markdown_of_every_registered_project_reads_as_text(self):
		"""Markdown files of added projects can be previewed."""
		for reference in self.more:
			self.assertEqual(self.preview(reference)[0], 200, reference)

	def test_project_folder_behind_a_link_counts_without_a_registry(self):
		"""A project reached through a link counts as inside without a registry."""
		if not self.links_supported:
			self.skipTest("no links")
		QuestionPaths = self.module().QuestionPaths
		from smk.dashboard import api_reads, shared
		linked = Path(F.ENV["HOME"]) / "linked"
		with patch.object(shared, "M", SimpleNamespace(PROJECTS=None, PROJECT=str(linked))):
			self.assertFalse(api_reads._outside_projects(QuestionPaths(linked), "note.md"))

	def test_markdown_of_a_project_reads_as_text(self):
		"""A Markdown file in the project is returned as text."""
		self.assertEqual(self.preview("docs/note.md"), (200, b"# Note\n"))

	def test_markdown_outside_the_projects_is_refused(self):
		"""Markdown outside the projects is refused, also when a link hides either name."""
		refused = (404, b"This Markdown file is outside the registered projects.\n")
		self.assertEqual(self.preview("~/away.md"), refused)
		self.assertEqual(self.preview("~/upper.MD"), refused)
		if self.links_supported:
			self.assertEqual(self.preview("docs/way.md"), refused)	# the name says Markdown
			self.assertEqual(self.preview("docs/way.txt"), refused)	# the file behind the link is Markdown

	def test_other_files_keep_their_preview(self):
		"""Files that are not Markdown are still previewed."""
		self.assertEqual(self.preview("~/away.txt"), (200, b"away text"))
		self.assertEqual(self.preview("docs/plain.txt"), (200, b"plain"))

	def test_a_click_on_markdown_stays_in_the_browser(self):
		"""The page leaves clicks on Markdown links to the browser and renders address parts."""
		self.assertIn("if (/\\.md$/i.test(reference) || event.button !== 0 ||", APP)
		self.assertIn('<a :href="questionFileUrl(part.reference)" target="_blank" rel="noopener"', PAGE)
		self.assertIn('<template x-if="part.url"><a :href="part.url" target="_blank" rel="noopener" x-text="part.text"></a></template>', PAGE)
		self.assertIn('<template x-if="!part.reference && !part.url"><span x-text="part.text">', PAGE)


class Reopen(unittest.TestCase):
	"""Tests for the warning when a message reopens a question."""
	def test_q_write_warns_before_it_reopens(self):
		"""Writing to a closed or answered question warns first, and an open one does not."""
		F.build()
		F.cli("q-add", "--title", "Warned", "--default", "a", "Go? (a) yes (b) no", check=True)
		number = re.search(r"Q(\d+)", F.cli("q-list", check=True)[1].split("Warned")[0].splitlines()[-1]).group(1)
		out = F.cli("q-write", number, "Another text (a) yes", check=True)[1]
		self.assertNotIn("WARNING", out)	# it waits for the author: an edit
		F.cli("q-answer", number, "a", check=True)
		F.cli("q-reply", number, "Done", check=True)
		F.cli("q-done", number, "finished", check=True)
		out = F.cli("q-write", number, "Again? (a) yes", check=True)[1]
		warning = "WARNING: Q%s is closed: this message reopens it and asks the author again." % number
		self.assertIn(warning, out)
		self.assertLess(out.index("WARNING"), out.index("reopen (it is closed)"))
		F.cli("q-answer", number, "a", check=True)
		lf.append(F.ENV["MASTER_LEDGER_FILE"], {"kind": "q", "id": int(number), "event": "followup", "text": "One more"},
		          {"kind": "q", "id": int(number), "event": "reply", "text": "Done."})
		F.cli("q-show", number, check=True)	# the follow-up must have been shown before the next message
		out = F.cli("q-write", number, "And again? (a) yes", check=True)[1]
		self.assertIn("WARNING: Q%s is answered: this message reopens it and asks the author again." % number, out)


class Page(unittest.TestCase):
	"""Checks on the dashboard page, script and style sheet."""
	def test_01_dark_warning_is_light_amber(self):
		"""The dark theme colors the advice warning light amber."""
		self.assertIn('[data-bs-theme="dark"] .advice-alert .advice-title, [data-bs-theme="dark"] .advice-alert .btn-outline-warning { --advice-warning: #f5b300; }', CSS)

	def test_03_question_row_button(self):
		"""A question row has one button labeled and styled by whose turn it is."""
		self.assertIn(':class="questionActionClass(q)"', PAGE)
		self.assertIn(':title="questionWantsAnswer(q) ? \'Answer this question\' : questionUnreadReply(q) ? \'Read the master reply\' : \'Open conversation\'"', PAGE)
		self.assertIn('@click="openQuestion(q.id)" x-text="questionAction(q)"></button>', PAGE)
		self.assertIn("questionUnreadReply(q) { return this.questionHasReply(q) && !q.read; },", APP)
		self.assertIn("questionWantsAnswer(q) { return q.turn === 'author' && !(q.author_wrote && this.questionUnreadReply(q)); },", APP)
		self.assertIn("questionAction(q) { return this.questionWantsAnswer(q) ? 'Answer' : this.questionHasReply(q) ? 'Answered' : this.questionState(q); },", APP)
		self.assertIn("questionActionClass(q) { return this.questionWaits(q) ? 'btn-yellow' : this.questionWantsAnswer(q) ? 'btn-primary' : !this.questionHasReply(q) ? 'btn-outline-secondary' : q.read ? 'btn-primary' : 'btn-success'; },", APP)

	def test_04_model_and_token_tags_are_neutral(self):
		"""Model and token tags in the task list use the neutral color."""
		tasks = panel("tasks", 'data-panel="questions"')
		for start in ('x-show="t.override_provider || t.override_model"', "m.title || 'Model that worked on the task'", 'x-show="t.view.tokens"'):
			tags = [line for line in tasks.splitlines() if start in line]
			self.assertTrue(tags)
			for line in tags:
				tag = line[line.rindex("<span", 0, line.index(start) + 1) if "<span" in line[:line.index(start)] else 0:]
				self.assertIn('class="badge bg-secondary-lt', tag[:tag.index("</span>")])
		for colour in ("bg-orange-lt", "bg-indigo-lt", "bg-teal-lt"):
			self.assertNotIn(colour, tasks)
		self.assertEqual(tasks.count("m.title || 'Model that worked on the task'"), 2)

	def test_08_empty_locks_show_one_state(self):
		"""With no locks the panel shows the empty message instead of the table."""
		locks = panel("locks", 'data-panel="sqlite"')
		self.assertIn('<table class="table table-sm card-table mb-0" x-show="!d(\'locks\') || d(\'locks\').rows.length">', locks)
		self.assertIn('role="status" x-show="d(\'locks\') && !d(\'locks\').rows.length"><div class="fw-bold">No file locks.</div>', locks)
		self.assertIn("A lock appears here while a session holds a file.", locks)
		self.assertEqual(locks.count("No file locks."), 1)

	def test_09_conversation_opens_at_the_latest_exchanges(self):
		"""A conversation opens at its latest exchanges with earlier messages and details folded."""
		self.assertIn("return starts[Math.max(0, starts.length - 5)];", APP)
		self.assertIn("showEarlier: false, from: firstShownMessage(question.messages) });", APP)
		self.assertIn('x-show="earlierMessages()" @click="showEarlierMessages()"', PAGE)
		self.assertIn("x-text=\"'Show earlier messages (' + earlierMessages() + ')'\"", PAGE)
		self.assertIn('x-for="(msg,i) in modal.question.messages.slice(earlierMessages())" :key="earlierMessages() + i"', PAGE)
		folded = PAGE[PAGE.index("'Project and topic · ' + questionProject(modal.question)"):PAGE.index('role="log" aria-label="Conversation"')]
		self.assertIn('id="conversation-project"', folded)
		self.assertIn('id="conversation-topic"', folded)
		self.assertIn("</div></details>", folded)
		self.assertIn('<details class="mb-3"><summary class="small text-secondary text-break" x-text="\'Project and topic', PAGE)
		composer = PAGE[PAGE.index(":class=\"!modal.question.approval && 'question-composer'\""):PAGE.index('@click="sendQuestion(true)"')]
		self.assertLess(composer.index('aria-label="Message"'), composer.index('id="question-keys"'))
		self.assertRegex(composer, r'id="question-keys"[^\n]*</div>\n      </div>\n')
		# The message box stands between the scrolling text and the buttons: it covers no message and no button.
		self.assertLess(PAGE.index('for="review-note"'), PAGE.index('class="question-dock"'))
		self.assertIn(".question-dock { flex: 0 0 auto;", CSS)
		self.assertNotIn("position: sticky; bottom", CSS)
		pictures = CSS[CSS.index(".question-pictures {"):CSS.index(".console {")]
		self.assertNotIn("overflow", pictures)
		self.assertNotIn("max-height: calc", pictures)

	def test_10_phone_title_has_its_own_row(self):
		"""On a phone the question title wraps to its own row."""
		self.assertIn('<div class="modal-header question-header gap-2"', PAGE)
		self.assertIn("@media (max-width: 575.98px) { .modal-header.question-header { flex-wrap: wrap; } .modal-header.question-header > .question-row { flex-basis: 100%; padding-right: 2.5rem; } }", CSS)

	def test_13_half_width_model_table(self):
		"""The half-width model panel has its own narrow table with all the data."""
		models = panel("models", 'data-panel="processes"')
		narrow, wide = models.split("</table>")[:2]
		self.assertIn("!isWide(PANELS.find(x => x.id === 'models'))\"", narrow)
		self.assertIn("&& isWide(PANELS.find(x => x.id === 'models'))\"", wide)
		self.assertIn("<th>Model / kind</th><th>Runs / judged</th><th>Outcome</th><th>Median / notes</th>", narrow)
		for piece in ('x-text="modelName(r.provider, r.model)"', 'x-text="r.kind"', "x-text=\"r.runs + ' / ' + r.judged\"",
		              "x-for=\"k in ['good','fixed','partial','bad']\"", "cap(k) + ' ' + (r.judged ? Math.round(100 * r.shares[k]) + '%' : '–')",
		              "(r.median_tokens == null ? '–' : fmtAxisK(r.median_tokens) + ' tok') + ' · ' + (r.median_seconds == null ? '–' : fmtSeconds(r.median_seconds, false) + ' s')",
		              ':title="r.median_tokens == null ? \'\' : Number(r.median_tokens).toLocaleString()"', 'x-if="r.notes.length"',
		              ">Notes</summary><div x-text=\"r.notes.join(' · ')\">", 'class="models-outcome small"'):
			self.assertIn(piece, narrow)
		self.assertIn("<th>Median tokens</th><th>Median s</th><th>Recent notes</th>", wide)
		self.assertIn(".models-outcome { display: grid; grid-template-columns: repeat(2, max-content); column-gap: .75rem; }", CSS)

	def test_14_database_health_comes_first(self):
		"""Database health is shown before the closed search and maintenance section."""
		sqlite = panel("sqlite", "<!-- One modal")
		box = sqlite.index("data-sqlite-maintenance")
		for first in ("x-text=\"'SQLite '", "<th>Database</th>", "dbReasons(db).join(' ')", "No databases."):
			self.assertLess(sqlite.index(first), box)
		end = sqlite.index("</div></details>\n      <table", box)
		for inside in ('id="semantic-docs"', 'id="force-rebuild-embeddings"', 'id="consolidation-history"',
		               "data-question-search", "Questions scan</strong>", "Docs scan</strong>"):
			self.assertTrue(box < sqlite.index(inside) < end, inside)
		self.assertLess(end, sqlite.index("<th>RAG tool</th>"))
		self.assertIn('<details class="mb-2" data-sqlite-maintenance><summary class="small" ', sqlite)	# closed until the user opens it
		self.assertIn("x-text=\"['Search and maintenance', q().question_search?.needs_setup && 'setup needed', q().embedding_rebuild?.running && 'rebuilding embeddings', q().embedding_rebuild?.message?.includes('failed') && 'embedding rebuild failed', q().question_scan && 'scanning questions', q().docs_scan && 'scanning docs'].filter(Boolean).join(' · ')\"", sqlite)

	def test_16_phone_keeps_the_panel_heights(self):
		"""The phone layout does not override the panel heights or scrolling."""
		self.assertNotIn("grid-auto-rows: auto", CSS)
		self.assertNotIn("grid-row: auto", CSS)
		self.assertNotIn("overflow: visible", CSS)
		for body in re.findall(r"(?m)^\s*\.panel-body \{([^}]*)\}", CSS[CSS.index("/* Loading sign"):]):
			self.assertNotRegex(body, r"(?<![\w-])(?:flex|height|max-height|overflow)(?:-y)?\s*:")
		self.assertIn("  .panel-body { background: linear-gradient(transparent, var(--tblr-bg-surface) 60%) bottom / 100% 2rem no-repeat local, linear-gradient(transparent, rgba(0, 0, 0, .28)) bottom / 100% .75rem no-repeat scroll; }", CSS)

	def test_17_panel_options_say_they_apply_at_once(self):
		"""The panel options say that changes apply at once."""
		self.assertIn('<span class="small text-secondary me-auto">Changes apply immediately</span><button class="btn btn-outline-danger" @click="toggleHidden(modal.pid)', PAGE)
		self.assertIn('Reset panel</button><button class="btn" data-bs-dismiss="modal">Close</button>', PAGE)

	def test_18_phone_chart_header(self):
		"""On a phone the token chart header is laid out as a two-column grid."""
		phone = CSS[CSS.index("/* Phones, token charts"):CSS.index("/* Loading sign")]
		self.assertIn("@media (max-width: 576px) {", phone)
		for rule in ('[data-panel^="usage-"] .card-header { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .5rem; }',
		             '[data-panel^="usage-"] .card-actions { display: contents !important; }',
		             '[data-panel^="usage-"] .card-actions select { width: 100% !important; max-width: 100%; }',
		             '[data-panel^="usage-"] .card-actions .gear { grid-area: 1 / 2; justify-self: end; }'):
			self.assertIn(rule, phone)

	def test_reload_keeps_the_shown_messages_and_the_position(self):
		"""Restoring a dialog keeps the earlier messages shown and the scroll position."""
		self.assertIn("showEarlier: m.showEarlier,", APP)
		restore = APP[APP.index("async restoreDialog()"):APP.index("async submitModal(")]
		shown = restore[restore.index("addEventListener('shown.bs.modal'"):restore.index("{ once: true });")]
		self.assertIn("if (this.modal.kind !== s.kind || this.modal.question?.id !== s.id) return;", shown)
		self.assertIn("document.querySelector('#dlg .modal-body').scrollTop = s.scroll;", shown)
		self.assertIn("await this.openQuestion(s.id, '', false);\n            if (s.from != null) this.modal.from = s.from;\n            if (s.showEarlier) this.modal.showEarlier = true;", restore)
		self.assertEqual(restore.count("scrollTop"), 1)

	def test_state_buttons_stay_on_one_row(self):
		"""The task state buttons do not wrap."""
		self.assertIn("  .task-filter .btn-list { gap: 0; flex-wrap: nowrap; }\n  .task-filter .btn-list > .btn { padding-left: .5rem; padding-right: .5rem; }", CSS)

	def test_tags_are_capitalised(self):
		"""The read state tags start with a capital letter and no Continuous tag is left."""
		self.assertNotIn(">Continuous<", PAGE)
		self.assertIn("x-text=\"p.unread ? 'Unread' : 'Read'\"", PAGE)


if __name__ == "__main__":
	unittest.main()
