"""Question and task texts through the real command line: own options in a text, talk of a button, and the buttons as the
dashboard shows them."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest import mock
for _name in [k for k in os.environ if k.startswith(("SMK_AGENT", "SESSION_MASTER_", "CLAUDE_", "MASTER_"))]:
	del os.environ[_name]  # the cases act as a master, also when an agent runs them
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402, F401  (shared test helper)
import dashfix as F  # noqa: E402
from dash_request import Client  # noqa: E402

SAY_OPTION = "stands in the text: put options before '--'"
SAY_BUTTON = "text names buttons, the question has none"


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PageWarning(unittest.TestCase):
	def test_each_add_question_form_warns(self):
		folder = Path(__file__).resolve().parent
		harness = tkit.load_path("taskloop_panel", folder / "test-kit-taskloop-panel.py").HARNESS
		app = folder.parents[1] / "session-master-kit/assets/v2/app.js"
		script = """
(async () => {
  const p = page(), dlg = {classList: {contains: () => false}};
  stub.document.getElementById = () => dlg;
  stub.document.activeElement = {closest: () => null};
  p.$nextTick = () => {}; // only form state, with no Bootstrap rendering
  p.closeModal = () => { p.modal = {kind: null}; };
  const open = () => p.openModal('addQuestion', {answer: 'A red quux'});
  answer = async (method, path, body) => {
    if (!body.allow_trigger) throw Object.assign(new Error('Trigger warning'), {code: 'trigger_words'});
    return {};
  };
  open();
  await p.sendQuestion(); // warns
  await p.sendQuestion(); // confirms and closes
  open();
  await p.sendQuestion(); // fresh form, identical draft
  p.closeModal(); // discard a warned draft
  open();
  await p.sendQuestion(); // fresh form again
  print(calls.filter(c => c[1] === '/questions').map(c => [c[2].text, !!c[2].allow_trigger]));
})();
"""
		run = subprocess.run(["node", "-", str(app)], input=harness + script, capture_output=True, text=True, timeout=15)
		self.assertEqual(run.returncode, 0, run.stderr)
		self.assertEqual(json.loads(run.stdout), [["A red quux", allow] for allow in (False, True, False, False)])


class Guard(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")
		cls.folder = Path(F.PROJ) / "guard"
		cls.folder.mkdir(exist_ok=True)

	def script(self, name="run.sh", mode=0o755):
		path = self.folder / name
		path.write_text("#!/bin/sh\necho hello\n", encoding="utf-8", newline="\n")
		path.chmod(mode)
		return "guard/" + name

	def ok(self, *args):
		code, out = F.cli(*args)
		self.assertEqual(code, 0, out)
		return out

	def added(self, *args):
		return int(self.ok("q-add", "--title", "Guard", *args).split("added Q")[1].split(":")[0])

	def refused(self, say, *args, code=2):
		before = self.ledger.ledger_events(False)
		got, out = F.cli(*args)
		self.assertEqual(got, code, out)
		self.assertIn(say, out)
		self.assertEqual(len(self.ledger.ledger_events(False)), len(before), out)

	def shown(self, n):
		"""(the labels and states of the buttons, the whole question) as the dashboard shows it."""
		code, _, raw = self.client.request("GET", "/api/v2/questions/%d" % n)
		self.assertEqual(code, 200, raw[:500])
		q = json.loads(raw)["data"]
		return [(s["label"], s["status"]) for s in q.get("scripts") or ()], json.dumps(q)

	def test_no_answer_needed_is_no_argument_of_a_script(self):
		"""Behind the script of --action it is still the option of the command, which excludes buttons."""
		add = ("q-add", "--title", "T", "--action", "Demo", self.script(), "--no-answer-needed")
		self.refused("action buttons wait for a decision", *add, "--", "Painted blue.")
		n = self.added("Which one?")
		self.refused("action buttons wait for a decision", "q-write", n, "--replace", *add[3:], "--", "Painted blue.")

	def test_options_behind_the_dashes_are_refused(self):
		script = self.script()
		n = self.added("Which one?")
		behind = ("--", "Run it", "--action", "Demo", script)
		self.refused(SAY_OPTION, "q-add", "--title", "T", *behind)
		self.refused(SAY_OPTION, "q-write", n, "--replace", *behind)
		self.refused(SAY_OPTION, "q-write", n, "--note", *behind)
		self.refused(SAY_OPTION, "q-write", n, "--replace", "--", "Text --default a")
		self.refused(SAY_OPTION, "q-split", n, "--", "Text --picture x.png")
		self.refused("'--action'", "q-reply", n, "Text in one word --action")
		self.refused("'--title'", "q-add", "--title", "T", "--", "Text --title U")
		late = ("--", "Painted blue. --no-answer-needed")
		self.refused("'--no-answer-needed'", "q-add", "--title", "T", *late)
		for command in (("q-write", n, "--replace"), ("q-write", n, "--note"), ("q-reply", n)):
			self.refused("'--no-answer-needed'", *command, *late)
		self.refused("'--outcome'", "t-done", "1", "--", "Result --outcome failed")
		self.refused("'--only-provider'", "t-add", "--title", "T", "--", "Task --only-provider x")
		self.ok("q-answer", n, "a")
		self.refused(SAY_OPTION, "q-reopen", n, "--", "Again --ask")
		self.assertEqual(self.shown(n)[0], [])
		self.assertNotIn("Run it", self.shown(n)[1])

	def test_backticks_and_other_flags_pass(self):
		n = self.added("--", "Use `--action` and `q-write --replace`, or ripgrep --hidden --no-ignore --default-branch?")
		self.assertIn("--no-ignore", self.shown(n)[1])
		self.ok("q-write", n, "--replace", "--", "Now ``--picture`` only")
		self.ok("t-add", "--title", "T", "--", "Run it with --hidden and `--on`")

	def test_options_before_the_dashes_attach_and_are_named(self):
		script = self.script()
		out = self.ok("q-add", "--title", "Guard", "--action", "Demo", script, "--", "Press the button?")
		n = int(out.split("added Q")[1].split(":")[0])
		self.assertIn("1 script button(s): Demo", out)
		self.assertEqual(self.shown(n)[0], [("Demo", "ready")])
		out = self.ok("q-write", n, "--replace", "--", "Press the button again?")
		self.assertIn(f"Q{n}: buttons: Demo", out)
		self.assertEqual(self.shown(n)[0], [("Demo", "ready")])
		out = self.ok("q-write", n, "--replace", "--action", "Second", script, "--", "Or the other button?")
		self.assertIn("Second", out)
		self.assertEqual(self.shown(n)[0], [("Second", "ready")])
		self.assertIn("other button", self.shown(n)[1])
		self.ok("q-write", n, "--note", "--", "The button stays.")
		self.assertIn("The button stays.", self.shown(n)[1])
		self.assertIn(f"Q{n}: no buttons", self.ok("q-add", "--title", "Plain", "Which?").replace(f"Q{n + 1}:", f"Q{n}:"))

	def test_trigger_words_warn_once_and_never_block(self):
		config = Path(F.KIT) / "session-master-config.json"
		words = {"question_trigger_words": ["zorble", "red quux"]}
		self.addCleanup(config.write_text, config.read_text(encoding="utf-8"), encoding="utf-8")
		config.write_text(json.dumps(dict(F.CONFIG, **words)), encoding="utf-8")
		n = self.added("Which zorbles or zorbled ones?")	# clean: only whole words count
		for command in (("q-add", "--title", "T", "A Zorble?"), ("q-add", "--title", "red quux", "Which?"),
		                ("q-write", n, "--replace", "--", "The zorble"), ("q-write", n, "--note", "--", "The zorble"),
		                ("q-reply", n, "The zorble")):
			self.refused("can trigger safeguards", *command)
		for extra, question, expected in (
		    (("--proposed-answers", json.dumps([{"id": "a", "text": "Keep it"}, {"id": "b", "text": "Pick zorble"}])), "Which?", "Pick zorble"),
		    (("--default", "Pick red quux"), "Which?\n(a) Keep it\n(b) Change it", "Pick red quux"),
		):
			with self.subTest(option=extra[0]):
				command = ("q-add", "--title", "T", *extra)
				self.refused("can trigger safeguards", *command, question)
				added = self.ok(*command, "--allow-trigger", "--", question)
				new_id = int(added.split("added Q")[1].split(":")[0])
				self.assertIn(expected, self.shown(new_id)[1])
		self.ok("q-write", n, "--replace", "--allow-trigger", "--", "The zorble")
		self.assertIn("The zorble", self.shown(n)[1])
		headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"}
		post = lambda **body: self.client.request("POST", "/api/v2/questions", headers, json.dumps(body).encode())
		with mock.patch.dict(self.client.api.D.M.CONFIG, words):
			before = len(self.ledger.ledger_events(False))
			status, _, raw = post(text="A red quux")
			self.assertEqual((status, len(self.ledger.ledger_events(False))), (422, before), raw)
			self.assertIn("red quux", json.loads(raw)["error"]["message"])
			self.assertEqual(post(text="A red quux", allow_trigger=True)[0], 201)
			self.assertEqual(post(text="Plain wording")[0], 201)

	def test_button_words_need_a_working_button(self):
		n = self.added("Which one?")
		for args in (("q-add", "--title", "T", "Press the Button"), ("q-write", n, "--replace", "--", "Two buttons below"),
		             ("q-write", n, "--note", "--", "Press the button."), ("q-reply", n, "Use the button"),
		             ("q-split", n, "--", "A button?"), ("q-edit", n, "--text", "A button?")):
			self.refused(SAY_BUTTON, *args)
		self.ok("q-write", n, "--replace", "--", "The `button` word, a push-button and buttonless")
		self.assertIn("needs a reason", F.cli("q-write", n, "--replace", "--no-button-check", "", "--", "A button")[1])
		self.refused("needs a reason", "q-edit", n, "--no-button-check", "   ", "--text", "A button?", code=1)
		self.ok("q-write", n, "--replace", "--no-button-check", "about the page itself", "--", "Is the button blue?")
		skipped = [e["reason"] for e in self.ledger.ledger_events(False) if e.get("event") == "button_check_skipped" and e.get("id") == n]
		self.assertEqual(skipped, ["about the page itself"])
		self.assertIn("Is the button blue?", self.shown(n)[1])

	def test_action_after_an_answer_and_clear(self):
		script = self.script("act.sh")
		n = self.added("Which one?")
		self.ok("q-answer", n, "a")
		self.ok("q-action", n, "--action", "Later", script)
		self.assertEqual([label for label, _ in self.shown(n)[0]], ["Later"])
		self.refused("disables them", "q-write", n, "--", "Press the button now?")
		self.ok("q-write", n, "--ask", "--", "Press the button now?")
		self.assertEqual(self.shown(n)[0], [("Later", "ready")])
		self.ok("q-action", n, "--clear")
		self.assertEqual(self.shown(n)[0], [])
		self.refused(SAY_BUTTON, "q-write", n, "--replace", "--", "Press the button?")

	def test_a_write_which_disables_buttons_is_refused(self):
		script = self.script("keep.sh")
		n = self.added("--action", "Keep", script, "--", "Which one?")
		self.ok("q-answer", n, "a")
		self.refused("disables them", "q-reply", n, "Done, press the button.")
		self.refused("disables them", "q-write", n, "--", "Done.")
		self.ok("q-reply", n, "--ask", "--", "Again: press the button?")
		self.assertEqual(self.shown(n)[0], [("Keep", "ready")])
		self.assertTrue(json.loads(self.shown(n)[1])["scripts_active"])
		self.ok("q-done", n)
		self.assertFalse(json.loads(self.shown(n)[1])["scripts_active"])
		self.refused("disables them", "q-write", n, "--note", "--", "Closed now.")
		self.refused("exclude each other", "q-write", n, "--clear-buttons", "--action", "L", script, "--", "x", code=1)
		out = self.ok("q-write", n, "--note", "--clear-buttons", "--", "Closed now.")
		self.assertIn("script buttons removed", out)
		self.assertEqual(self.shown(n)[0], [])

	def test_a_message_and_its_buttons_are_one_write(self):
		"""A stop between the two would leave a new text with the old buttons."""
		script = self.script("both.sh")
		n = self.added("--action", "Old", script, "--", "Which one?")

		def written(*args):
			"""Run the command; the one ledger row which changes the buttons holds its text too."""
			path = Path(F.ENV["MASTER_LEDGER_FILE"])
			before = len(path.read_text(encoding="utf-8").splitlines())
			self.ok(*args)
			rows = [json.loads(line)["put"] for line in path.read_text(encoding="utf-8").splitlines()[before:]]
			changed = [row for row in rows if any("/script/" in key for key in row)]
			self.assertEqual(len(changed), 1, rows)
			self.assertIn(args[-1], [value.get("text") for value in changed[0].values()], rows)
			return self.shown(n)[0]

		self.assertEqual(written("q-write", n, "--replace", "--action", "New", script, "--", "Which now?"), [("New", "ready")])
		self.assertEqual(written("q-write", n, "--replace", "--clear-buttons", "--", "Which then?"), [])
		for number, command in enumerate((("q-write", n, "--note"), ("q-reply", n), ("q-write", n))):	# message, reply, reopen
			self.ok("q-action", n, "--action", "Old", script)
			if number:
				self.ok("q-answer" if number == 1 else "q-done", n, "a")
			self.assertEqual(written(*command, "--clear-buttons", "--", "Next %d?" % number), [])

	def test_buttons_stay_while_one_runs(self):
		n = self.added("--action", "Keep", self.script("busy.sh"), "--", "Which one?")
		folder = Path(F.STATE) / "question-scripts"
		folder.mkdir(exist_ok=True)
		runs = folder / "runs.json"
		before = runs.read_text(encoding="utf-8") if runs.exists() else "{}"
		runs.write_text(json.dumps({"r1": {"q": n, "label": "Keep", "action": "x", "status": "starting", "started": time.time() + 60}}), encoding="utf-8")
		try:
			for command in (("q-write", n, "--replace"), ("q-write", n, "--note"), ("q-reply", n)):
				self.refused("of Q%d runs" % n, *command, "--clear-buttons", "--", "Which then?", code=1)
		finally:
			runs.write_text(before, encoding="utf-8")
		self.ok("q-write", n, "--replace", "--clear-buttons", "--", "Which then?")

	def test_open_again_is_the_author_s_follow_up(self):
		n = self.added("--action", "Open", self.script("open.sh"), "--", "Which one?")
		self.ok("q-done", n)
		q = json.loads(self.shown(n)[1])
		self.assertFalse(q["scripts_active"])
		code, _, raw = self.client.request("POST", "/api/v2/questions/%d/followup" % n,
		                                   {"Content-Type": "application/json", "Origin": "http://127.0.0.1:8000"},
		                                   json.dumps({"text": "Open again.", "revision": q["revision"]}).encode())
		self.assertEqual(code, 200, raw[:500])
		self.assertTrue(json.loads(self.shown(n)[1])["scripts_active"])

	def test_broken_scripts_are_errors(self):
		n = self.added("Which one?")
		self.refused("cannot read", "q-action", n, "--action", "L", "guard/none.sh", code=1)
		if os.name != "nt":
			self.refused("not executable", "q-write", n, "--replace", "--action", "L", self.script("plain.sh", 0o644), "--", "Run?", code=1)
		script = self.script("soon.sh")
		self.ok("q-action", n, "--action", "L", script)
		(Path(F.PROJ) / script).write_text("#!/bin/sh\necho changed\n", encoding="utf-8", newline="\n")
		self.refused(SAY_BUTTON, "q-write", n, "--replace", "--", "Press the button?")
		from smk.ledger import script_actions
		actions = script_actions.of(self.ledger.ledger_events(False), n)
		with self.assertRaisesRegex(Exception, "changed"):
			script_actions._read_back(n, actions)
		with self.assertRaisesRegex(Exception, "differ"):
			script_actions._read_back(n, [dict(actions[0], args=["other"])])
		(Path(F.PROJ) / script).unlink()
		with self.assertRaisesRegex(Exception, "missing"):
			script_actions._read_back(n, actions)

	def test_attaching_reads_the_buttons_back(self):
		"""A button which does not work once it is stored is an error of the command, not a success."""
		n = self.added("Which one?")
		script = self.script("gone.sh")
		self.ok("q-action", n, "--action", "L", script)
		from smk.ledger import append, script_actions
		actions, real = script_actions.of(self.ledger.ledger_events(False), n), append.ledger_append

		def saved(changes, *args, **kw):
			result = real(changes, *args, **kw)
			(Path(F.PROJ) / script).unlink()
			return result
		with mock.patch.object(script_actions, "refuse_others", lambda: None), mock.patch.object(append, "ledger_append", saved), \
				self.assertRaisesRegex(Exception, "does not work"):
			script_actions.attach(n, actions)

	def test_the_dashboard_passes_the_author_s_words(self):
		with mock.patch.dict(F.ENV, SESSION_MASTER_DASHBOARD_WRITE="1"):
			self.ok("t-add", "--title", "Dash", "--", "The author writes --source and button")


if __name__ == "__main__":
	unittest.main()
