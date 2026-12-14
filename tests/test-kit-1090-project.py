#!/usr/bin/env python3
"""10.9.0 tests: project labels of questions (`q-add --project`, default project, old entries), `q-list|t-list --project`, and the
rendered dashboard (`data-project` on open questions, open tasks and completed tasks). Usage: python3 test-kit-1090-project.py [KIT_PROJECT_ROOT] [-v]"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
	sys.argv = [sys.argv[0]] + sys.argv[2:]
KIT = os.path.join(ROOT, "session-master-kit")

OLD_QUESTIONS = (
	"# Open questions for the user\n\n## Open\n\n"
	"### Q7 | old question\n- Asked: 2026-01-02 (last: 2026-01-02)\n- Board: -\n- Where: -\n- Question: old text\n- Status: open\n\n"
	"## Answered\n\n")


def scrubbed_env(**extra):
	"""Return the environment without kit, session and provider variables, plus the quiet test settings and `extra` overrides."""
	env = {k: v for k, v in os.environ.items()
	       if not any(t in k for t in ("MASTER", "PROJECT_DIR", "SESSION_ID", "SESSION_PID", "CODEX", "GEMINI", "ANTIGRAVITY", "WRITE_GATE",
	                                   "CONTEXT_CAP", "REREAD", "LEDGER_OK", "SMK_"))}
	env.update(MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1", PYTHONIOENCODING="utf-8",
	           AGY_BIN="none")
	env.update({k: str(v) for k, v in extra.items()})
	return env


class QuestionProject(unittest.TestCase):
	"""A temp project named `demo-proj` with an isolated state dir; this test process is the master session."""

	def setUp(self):
		"""Copy the kit into a temp project and prepare the isolated environment of the master session."""
		self.tmp = tempfile.mkdtemp(prefix="kit1090p-")
		self.addCleanup(shutil.rmtree, self.tmp, True)
		self.proj = os.path.join(self.tmp, "demo-proj")
		os.makedirs(os.path.join(self.proj, "docs", "agent-status"))
		shutil.copytree(KIT, os.path.join(self.proj, "session-master-kit"),
		                ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", "plugins", "briefs", ".state", "session-master-config.json"))
		self.state = os.path.join(self.tmp, "state")
		os.makedirs(self.state)
		home = os.path.join(self.tmp, "home")
		os.makedirs(home)
		self.env = scrubbed_env(SESSION_MASTER_DIR=self.state, CLAUDE_MASTER_DIR=self.state, SESSION_MASTER_PID=os.getpid(),
		                        CLAUDE_SESSION_PID=os.getpid(), HOME=home, USERPROFILE=home)

	def run_k(self, *args):
		"""Run master.py of the temp project with `args` and return (exit code, stdout plus stderr)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", "master.py")] + list(args), cwd=self.proj,
		                   env=self.env, capture_output=True, text=True, timeout=120)
		return r.returncode, r.stdout + r.stderr

	def ok(self, *args):
		"""Run master.py, assert that it exits with 0 and return its output."""
		rc, out = self.run_k(*args)
		self.assertEqual(rc, 0, "%s -> %s" % (" ".join(args), out))
		return out

	def read(self, rel):
		"""Return the text of the project file `rel`."""
		with open(os.path.join(self.proj, rel), encoding="utf-8") as f:
			return f.read()

	def test_q_add_default_and_explicit_project(self):
		"""`q-add` stores the folder name by default and `--project NAME` when given; both show in the view and in `q-list --full`."""
		self.ok("claim", "m1090p")
		self.ok("q-add", "--title", "plain", "default question")
		self.ok("q-add", "--title", "other", "--project", "Other App", "other question")
		view = self.read("docs/open-questions.md")
		self.assertIn("### Q1 | plain\n- Project: demo-proj\n", view)
		self.assertIn("### Q2 | other\n- Project: Other App\n", view)
		self.assertIn("- Project: Other App", self.ok("q-list", "--full"))

	def test_q_list_filter(self):
		"""`q-list --project` keeps only that project's open questions; without it all are listed."""
		self.ok("claim", "m1090p")
		self.ok("q-add", "--title", "plain", "default question")
		self.ok("q-add", "--title", "other", "--project", "Other App", "other question")
		out = self.ok("q-list", "--project", "Other App")
		self.assertIn("Q2 ", out)
		self.assertNotIn("Q1 ", out)
		out = self.ok("q-list", "--project", "demo-proj")
		self.assertIn("Q1 ", out)
		self.assertNotIn("Q2 ", out)
		out = self.ok("q-list")
		self.assertIn("Q1 ", out)
		self.assertIn("Q2 ", out)

	def test_old_question_counts_as_default_project(self):
		"""An entry without a `- Project:` line (written before 10.9.0) belongs to the default project and is not rewritten."""
		with open(os.path.join(self.proj, "docs", "open-questions.md"), "w", encoding="utf-8", newline="") as f:
			f.write(OLD_QUESTIONS)
		self.ok("claim", "m1090p")
		self.assertIn("Q7 ", self.ok("q-list", "--project", "demo-proj"))
		self.assertNotIn("Q7 ", self.ok("q-list", "--project", "Other App"))
		self.ok("q-add", "--title", "new", "--project", "Other App", "new question")
		view = self.read("docs/open-questions.md")
		self.assertIn("### Q7 | old question\n- Asked", view)
		self.assertIn("### Q8 | new\n- Project: Other App\n", view)

	def test_t_add_project_and_t_list_filter(self):
		"""`t-add --project` labels a task; `t-list --project` filters open tasks and, with `--all`, done ones."""
		self.ok("claim", "m1090p")
		self.ok("t-add", "--title", "plain", "default task")
		self.ok("t-add", "--title", "other", "--project", "Other App", "other task")
		self.ok("t-add", "--title", "other done", "--project", "Other App", "finished task")
		self.ok("t-done", "3", "finished")
		out = self.ok("t-list", "--all", "--project", "Other App")
		self.assertIn("T2 ", out)
		self.assertIn("T3 DONE", out)
		self.assertNotIn("T1 ", out)
		out = self.ok("t-list", "--project", "demo-proj")
		self.assertIn("T1 ", out)
		self.assertNotIn("T2 ", out)

	def test_bad_project_is_refused(self):
		"""A multi-line project label is refused with a usage error and nothing is added."""
		self.ok("claim", "m1090p")
		rc, out = self.run_k("q-add", "--title", "bad", "--project", "a\nb", "question")
		self.assertNotEqual(rc, 0, out)
		self.assertNotIn("Q1", self.ok("q-list"))

	def test_dashboard_html_has_project_on_questions_and_done_tasks(self):
		"""The rendered dashboard marks open questions, open tasks and completed tasks with `data-project` and lists every project."""
		self.ok("claim", "m1090p")
		self.ok("t-add", "--title", "open mine", "open default task")
		self.ok("t-add", "--title", "open other", "--project", "Other App", "open other task")
		self.ok("t-add", "--title", "done other", "--project", "Other App", "done other task")
		self.ok("t-done", "3", "finished")
		self.ok("q-add", "--title", "q default", "default question")
		self.ok("q-add", "--title", "q other", "--project", "Other App", "other question")
		out_file = os.path.join(self.tmp, "dash.html")
		self.ok("dashboard", "--html", out_file)
		page = self.read(os.path.relpath(out_file, self.proj))
		tags = re.findall(r"data-kind='(task|question)'(?: data-state='[^']*')? data-project='([^']*)' data-id='(\d+)'", page)
		self.assertIn(("question", "demo-proj", "1"), tags)
		self.assertIn(("question", "Other App", "2"), tags)
		self.assertIn(("task", "Other App", "3"), tags)
		self.assertIn(("task", "demo-proj", "1"), tags)
		self.assertIn('<option value="p:Other App">Other App</option>', page)
		self.assertIn('<option value="p:demo-proj">demo-proj</option>', page)
		self.assertIn('id="smk-question-count"', page)


if __name__ == "__main__":
	unittest.main()
