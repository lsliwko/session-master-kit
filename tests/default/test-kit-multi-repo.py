"""One coordination home and two registered repositories with their own hard rules, docs, tools and same-named files.

Every check proves that a project sees only its own rules, brief texts, search results, file claims and copy source, that the
hooks refuse writes across projects, and that a home without a registry behaves as before. No live providers."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
SKIP = shutil.ignore_patterns("plugins", "briefs", "__pycache__", "session-master*.json")
TEMPLATE = ("# Alpha brief\n\n```\nALPHA TEMPLATE <Project> repo <absolute path>.\n"
            "0. RULES: Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md` at the top of your status file.\n"
            "   Status file: docs/agent-status/<job>-<yyyymmdd>.md.\n1. MODEL: <mid | light | top | deep>\n   STOP AFTER: report.\n"
            "7. REPORT: six lines.\n```\n")


def write(path, text):
	"""Write TEXT to PATH, creating its folders."""
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(text, encoding="utf-8")


def tree(root):
	"""Every file below ROOT with its content, for before/after comparisons."""
	return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def make_repos(root):
	"""Create the alpha and beta repositories: same file names, different content, rules, docs and tools folders."""
	alpha, beta = root / "alpha", root / "beta"
	for repo, mark, docs, tools in ((alpha, "ALPHA", "docs", "tools"), (beta, "BETA", "handbook", "scripts")):
		write(repo / "AGENTS.md", "# %s agents\n" % mark)
		write(repo / "src" / "shared.py", "def shared_helper():\n    return '%s_MARK'\n\n\ndef %s_only():\n    pass\n" % (mark, mark.lower()))
		write(repo / docs / "guide.md", "# Guide\n\n%s guide frobnicate %s_ONLY\n" % (mark, mark))
		write(repo / tools / "build.py", "print('%s build')\n" % mark)
	write(alpha / "docs" / "hard-rules.md", "# Alpha rules\n\n1. ALPHA RULE: alpha only.\n")
	write(beta / "RULES.md", "# Beta rules\n\n1. BETA RULE: beta only.\n")
	write(alpha / "tools" / "brief.md", TEMPLATE)
	return alpha, beta


def registry_config(alpha, beta):
	"""The home configuration that registers both repositories."""
	return {"project_name": "Home", "projects": {
		"alpha": {"folder": str(alpha), "hard_rules": "docs/hard-rules.md", "brief_template": "tools/brief.md", "pitfalls": ["ALPHA PITFALL"],
		          "code_search": {"roots": ["src"]}, "doc_search": {"globs": ["docs/**/*.md"]}},
		"beta": {"folder": str(beta), "hard_rules": "RULES.md", "docs": "handbook", "tools": "scripts",
		         "code_search": {"roots": ["src"]}, "doc_search": {"globs": ["handbook/**/*.md"]}}}}


class MultiRepo(unittest.TestCase):
	"""Real registry, CLI, hooks, search, file claims and copies on two dummy repositories."""

	@classmethod
	def setUpClass(cls):
		"""Give the fixture isolated settings, state, sources and user directories."""
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		cls.root = root = Path(tmp.name).resolve()
		cls.home, cls.state, cls.user = root / "home", root / "state", root / "user"
		for folder in (cls.home, cls.state, cls.user):
			folder.mkdir()
		cls.alpha, cls.beta = make_repos(root)
		cls.kit = cls.home / "session-master-kit"
		shutil.copytree(KIT, cls.kit, ignore=SKIP)
		write(cls.home / "docs" / "hard-rules.md", "# Home rules\n\n1. HOME RULE: home only.\n")
		write(cls.home / "AGENTS.md", "# Home agents\n")
		write(cls.kit / "session-master-config.json", json.dumps(registry_config(cls.alpha, cls.beta)))
		cls.before = {repo: tree(repo) for repo in (cls.alpha, cls.beta)}
		cls.env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE"))}
		cls.env.update(HOME=str(cls.user), USERPROFILE=str(cls.user), SESSION_MASTER_DIR=str(cls.state),
		               SESSION_MASTER_PID=str(os.getpid()), SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1",
		               MASTER_NO_BUILD_CHECK="1")
		patch = mock.patch.dict(os.environ, cls.env, clear=True)
		patch.start()
		cls.addClassCleanup(patch.stop)
		cls.d = tkit.load_path("fixture_multi_repo_dashboard", cls.kit / "dashboard.py")
		cls.m = cls.d.M

	def run_kit(self, script, *args, cwd=None, key=None, stdin=None, kit=None):
		"""Run a kit script of the fixture; KEY sets the agent's project variable. Returns (code, stdout, stderr)."""
		env = dict(self.env, **({"SESSION_MASTER_PROJECT_ID": key} if key else {}))
		r = subprocess.run([sys.executable, "-I", str((kit or self.kit) / script), *map(str, args)], cwd=str(cwd or self.home), env=env,
		                   input=stdin, capture_output=True, text=True, timeout=120)
		return r.returncode, r.stdout, r.stderr

	def test_registry_fields(self):
		"""Own files and folders resolve inside each repository; malformed values are refused."""
		reg = self.m.PROJECTS
		self.assertEqual(reg.own_file("alpha", "hard_rules"), str(self.alpha / "docs" / "hard-rules.md"))
		self.assertEqual(reg.own_file("beta", "hard_rules"), str(self.beta / "RULES.md"))
		self.assertIsNone(reg.own_file("beta", "brief_template"))
		self.assertIsNone(reg.own_file("home", "hard_rules"))
		self.assertEqual((reg.place("beta", "docs"), reg.place("beta", "tools")), (str(self.beta / "handbook"), str(self.beta / "scripts")))
		self.assertEqual(reg.place("alpha", "tools"), str(self.alpha / "tools"))
		text = reg.instructions("beta")
		self.assertIn(str(self.beta / "handbook"), text)
		self.assertIn(str(self.beta / "scripts"), text)
		self.assertNotIn(str(self.alpha), text)
		for field, value in (("hard_rules", ""), ("docs", 3), ("brief_template", " "), ("pitfalls", "one"), ("pitfalls", [""])):
			with self.assertRaises(ValueError):
				type(reg)(str(self.home), str(self.state), {"projects": {"extra": {"folder": str(self.root / "extra"), field: value}}})

	def test_rules_per_project(self):
		"""`rules` prints the file of the selected, named or working-folder project and nothing of the others."""
		hr = self.m._submod("hard_rules")
		self.assertEqual(hr.rules_name("home"), "docs/hard-rules.md")
		for key, mark in (("home", "HOME RULE"), ("alpha", "ALPHA RULE"), ("beta", "BETA RULE")):
			text = hr.read_rules(key)
			self.assertIn(mark, text)
			self.assertEqual(sum(m in text for m in ("HOME RULE", "ALPHA RULE", "BETA RULE")), 1, key)
		for args, cwd, key, mark, other in ((("--project", "alpha"), None, None, "ALPHA RULE", "BETA"),
		                                    ((), None, "beta", "BETA RULE", "ALPHA"),
		                                    ((), self.alpha, None, "ALPHA RULE", "HOME"),
		                                    (("--project", "beta", "--kind", "code"), self.alpha, "alpha", "BETA RULE", "ALPHA"),
		                                    ((), None, None, "HOME RULE", "ALPHA")):
			code, out, err = self.run_kit("master.py", "rules", *args, cwd=cwd, key=key)
			self.assertEqual(code, 0, err)
			self.assertIn(mark, out)
			self.assertNotIn(other, out)
		code, out, _ = self.run_kit("master.py", "rules", "--project", "beta")
		self.assertIn("(full file: %s)" % (self.beta / "RULES.md"), out)
		code, _, err = self.run_kit("master.py", "rules", "--project", "gamma")
		self.assertNotEqual(code, 0)
		self.assertIn("unknown project", err)
		with contextlib.redirect_stderr(io.StringIO()):
			text = hr.brief_text("0. RULES: Read %s first (whole) and write `Hard rules read: %s`." % ((self.alpha / "docs" / "hard-rules.md",) * 2),
			                     ["code"], key="alpha")
		self.assertIn("rules --project alpha --kind code", text)
		self.assertIn("Hard rules read: %s (code)" % (self.alpha / "docs" / "hard-rules.md"), text)

	def test_briefs_and_brief_hook(self):
		"""Each brief names its own rules, docs, tools, template and pitfalls; the brief hook refuses home rules for a repo agent."""
		for args in (("claim", "fixture"), ("t-add", "--project", "alpha", "--title", "Alpha job", "Change alpha"),
		             ("t-add", "--project", "beta", "--title", "Beta job", "Change beta")):
			code, _, err = self.run_kit("master.py", *args)
			self.assertEqual(code, 0, err)
		briefs = {}
		for job, task, extra in (("ajob", 1, ("--kind", "code")), ("bjob", 2, ())):
			code, _, err = self.run_kit("master.py", "brief", job, "--task", task, *extra)
			self.assertEqual(code, 0, err)
			briefs[job] = next((self.kit / "briefs").glob("t%d-%s.md" % (task, job))).read_text(encoding="utf-8")
		alpha, beta = briefs["ajob"], briefs["bjob"]
		for text in ("ALPHA TEMPLATE", "ALPHA PITFALL", "rules --project alpha --kind code", str(self.alpha / "docs" / "hard-rules.md"),
		             str(self.alpha / "tools"), "holds the status file and registry"):
			self.assertIn(text, alpha)
		for text in ("Read %s first" % (self.beta / "RULES.md"), "Hard rules read: %s" % (self.beta / "RULES.md"), str(self.beta / "handbook"),
		             str(self.beta / "scripts")):
			self.assertIn(text, beta)
		self.assertNotIn(str(self.beta), alpha)
		self.assertNotIn(str(self.alpha), beta)
		self.assertNotIn("ALPHA", beta)
		self.assertNotIn("docs/hard-rules.md", beta)
		home_rules = beta.replace(str(self.beta / "RULES.md"), "docs/hard-rules.md")
		for prompt, denied in ((alpha, False), (beta, False), (home_rules, True)):
			payload = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "cwd": str(self.home),
			           "tool_input": {"description": "T2 job", "prompt": prompt, "model": "sonnet"}}
			_, out, err = self.run_kit("agent-brief-hook.py", stdin=json.dumps(payload))
			self.assertEqual("its brief must name that project's hard rules" in out + err, denied, out + err)

	def guard(self, tool, inp, key=None, agent=None, cwd=None):
		"""The built-in PreToolUse reason for one tool call of an agent of project KEY (or of native agent AGENT)."""
		raw = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(cwd or self.home), "tool_input": inp}
		if agent:
			raw["agent_id"] = agent
		_, data = self.m.P.normalize_hook_payload(raw)
		procs = [{"kind": "agent", "agent": "t2-bjob", "agent_id": "native-beta", "project_id": "beta"}]
		from smk.hooks import before_tool
		with mock.patch.object(self.m.PROJECTS, "selected", key), mock.patch.object(before_tool.running, "read_procs", return_value=procs):
			return before_tool._hook_builtin_reason(data)

	def test_write_guard(self):
		"""An agent writes only its own repository and, at home, its status file; reads and the master session stay free."""
		a, b, h = self.alpha, self.beta, self.home
		write_file = lambda path: {"file_path": str(path), "content": "x"}  # noqa: E731
		cases = [("Write", write_file(a / "src" / "shared.py"), "alpha", None, a, False),
		         ("Write", write_file(b / "src" / "shared.py"), "alpha", None, a, True),
		         ("Write", write_file(h / "docs" / "agent-status" / "t1-ajob.md"), "alpha", None, a, False),
		         ("Edit", {"file_path": str(h / "AGENTS.md"), "old_string": "a", "new_string": "b"}, "alpha", None, a, True),
		         ("Bash", {"command": "echo x > ../beta/src/shared.py"}, "alpha", None, a, True),
		         ("Bash", {"command": "cp src/shared.py ../beta/src/"}, "alpha", None, a, True),
		         ("Bash", {"command": "rm ../beta/tools/build.py"}, "alpha", None, a, True),
		         ("Bash", {"command": "cat ../beta/src/shared.py"}, "alpha", None, a, False),
		         ("Bash", {"command": "echo x > src/new.py"}, "alpha", None, a, False),
		         ("Write", write_file(b / "src" / "shared.py"), "home", None, h, True),
		         ("Write", write_file(b / "src" / "shared.py"), None, None, h, False),
		         ("Write", write_file(self.root / "outside.txt"), "beta", None, b, False),
		         ("Write", write_file(a / "src" / "shared.py"), None, "native-beta", h, True),
		         ("Write", write_file(b / "src" / "shared.py"), None, "native-beta", h, False)]
		for tool, inp, key, agent, cwd, denied in cases:
			reason = self.guard(tool, inp, key, agent, cwd)
			self.assertEqual(bool(reason and "cannot write" in reason), denied, (tool, inp, key, agent, reason))

	def test_foreign_write_refused_before_file_lock(self):
		"""A write into another project is refused as foreign even while that project's agent holds a file lock on the target."""
		target = self.beta / "src" / "shared.py"
		lock = {target.as_posix(): {"owner": "t2-bjob", "pid": os.getpid() + 1, "project_id": "beta"}}
		from smk.hooks import before_tool
		with mock.patch.object(before_tool.file_locks, "read_file_locks", return_value=lock):
			reason = self.guard("Write", {"file_path": str(target), "content": "x"}, "alpha", None, self.alpha)
		self.assertIn("cannot write", reason or "")

	def test_search_isolation(self):
		"""Same file names, separate databases: each project finds only its own symbols and docs; `all` labels every result."""
		for tool in ("code-search.py", "doc-search.py"):
			code, _, err = self.run_kit(tool, "index", "--project", "all")
			self.assertEqual(code, 0, err)
		for key in ("alpha", "beta"):
			self.assertTrue((self.state / "rag" / "projects" / key / "code.sqlite").is_file())
		_, out, _ = self.run_kit("code-search.py", "def", "alpha_only", "--project", "beta")
		self.assertNotIn("alpha_only()", out)
		_, out, _ = self.run_kit("code-search.py", "def", "alpha_only", cwd=self.alpha)
		self.assertIn("alpha_only()", out)
		_, out, _ = self.run_kit("code-search.py", "def", "beta_only", key="beta", cwd=self.alpha)
		self.assertIn("beta_only()", out)
		_, out, _ = self.run_kit("doc-search.py", "q", "frobnicate", "--project", "beta")
		self.assertIn("BETA_ONLY", out)
		self.assertNotIn("ALPHA_ONLY", out)
		_, out, _ = self.run_kit("doc-search.py", "q", "frobnicate", "--project", "all")
		parts = re.split(r"(?m)^\[([\w-]+)\]$", out)
		sections = dict(zip(parts[1::2], parts[2::2]))
		self.assertIn("ALPHA_ONLY", sections["alpha"])
		self.assertNotIn("BETA", sections["alpha"])
		self.assertIn("BETA_ONLY", sections["beta"])
		self.assertNotIn("ALPHA", sections["beta"])

	def test_file_locks_and_copies(self):
		"""Two agents claim the same relative file name in their own repositories; copies start from the task's repository."""
		m = self.m
		with mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			for key, owner in (("alpha", "t1-ajob"), ("beta", "t2-bjob")):
				with mock.patch.object(m.PROJECTS, "selected", key):
					m.lock_files(owner, ["src/shared.py"])
			locks = m.read_file_locks()
			self.assertEqual({p: (r["owner"], r["project_id"]) for p, r in locks.items()},
			                 {(self.alpha / "src" / "shared.py").as_posix(): ("t1-ajob", "alpha"),
			                  (self.beta / "src" / "shared.py").as_posix(): ("t2-bjob", "beta")})
			for owner in ("t1-ajob", "t2-bjob"):
				m.unlock_files(owner)
		copies = m._submod("copies")
		with mock.patch.dict(m.CONFIG, {"copies": {"source": str(self.home)}}):
			self.assertEqual(copies.default_source(m.PROJECTS.folder("beta")), m.PROJECTS.folder("beta"))
			self.assertEqual(copies.default_source(m.PROJECTS.folder("home")), str(self.home))

	def test_zz_repositories_untouched(self):
		"""Nothing of the kit was written into either repository (runs last)."""
		for repo, files in self.before.items():
			self.assertEqual(tree(repo), files, repo)


class OneRepo(unittest.TestCase):
	"""Without a registry the rules command, the projects list and the brief texts stay as they were."""

	def test_single_home(self):
		"""Relative rules path, no project header and the plain home listing."""
		with tempfile.TemporaryDirectory() as folder:
			root = Path(folder).resolve()
			home, state, user = root / "home", root / "state", root / "user"
			kit = home / "session-master-kit"
			shutil.copytree(KIT, kit, ignore=SKIP)
			for path in (state, user):
				path.mkdir()
			write(home / "docs" / "hard-rules.md", "# Rules\n\n1. ONLY RULE.\n")
			env = {k: v for k, v in os.environ.items() if not any(
				part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE"))}
			env.update(HOME=str(user), USERPROFILE=str(user), SESSION_MASTER_DIR=str(state), SESSION_MASTER_PID=str(os.getpid()),
			           SESSION_MASTER_SERVER="off", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1")

			def run(*args):
				"""Run master.py in the single home."""
				r = subprocess.run([sys.executable, "-I", str(kit / "master.py"), *args], cwd=str(home), env=env, capture_output=True,
				                   text=True, timeout=120)
				self.assertEqual(r.returncode, 0, r.stderr)
				return r.stdout

			self.assertEqual(run("rules"), "# Rules\n\n1. ONLY RULE.\n\nRules for every kind: 1 of 1; left out: none (full file: docs/hard-rules.md)\n")
			self.assertEqual(json.loads(run("projects")), {"home": {"folder": str(home)}})
			run("claim", "fixture")
			run("t-add", "--title", "Job", "Change")
			run("brief", "job", "--task", "1")
			text = next((kit / "briefs").glob("t1-job.md")).read_text(encoding="utf-8")
			self.assertIn("Read docs/hard-rules.md first (whole) and write `Hard rules read: docs/hard-rules.md`", text)
			self.assertNotIn("Docs: ", text)
			self.assertNotIn("Project home", text)


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
