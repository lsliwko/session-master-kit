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
		                   input=stdin, capture_output=True, text=True, timeout=600)
		return r.returncode, r.stdout, r.stderr

	def session_context(self, payload=None, key=None, cwd=None, source="startup", hostenv=None):
		"""Text the SessionStart hook adds for one session."""
		data = dict({"hook_event_name": "SessionStart", "source": source, "session_id": "fixture"}, **(payload or {}))
		with mock.patch.dict(self.env, hostenv or {}):
			code, out, err = self.run_kit("master.py", "session-hook", key=key, cwd=cwd, stdin=json.dumps(data))
		self.assertEqual((code, err), (0, ""))
		return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""

	def handover_files(self):
		"""Give every folder a handover of its own for one test."""
		for folder, mark in ((self.home, "HOME"), (self.alpha, "ALPHA"), (self.beta, "BETA")):
			path = folder / "docs" / "handover.md"
			write(path, "%s_HANDOVER\n" % mark)
			self.addCleanup(path.unlink, missing_ok=True)

	def test_session_start_home(self):
		"""A home session gets the home handover (only its path where CLAUDE.md imports it) and one line per added project."""
		self.handover_files()
		own, rules = self.home / "docs" / "handover.md", self.home / "CLAUDE.md"
		self.addCleanup(rules.unlink, missing_ok=True)
		for source, imports in (("startup", ""), ("compact", "@docs/handover.md\n"), ("compact", "```\n@docs/handover.md\n```\n")):
			write(rules, imports)
			text = self.session_context({"cwd": str(self.home)}, source=source, hostenv={"CLAUDE_PROJECT_DIR": str(self.home)})
			self.assertEqual(("HOME_HANDOVER" in text, str(own) in text), (imports != "@docs/handover.md\n", True), (imports, text))
			self.assertNotRegex(text, "ALPHA_HANDOVER|BETA_HANDOVER")
			for key, repo in (("alpha", self.alpha), ("beta", self.beta)):
				line = "[%s] %s: handover %s (read it when you work on this project)" % (key, key, repo / "docs" / "handover.md")
				self.assertEqual(text.splitlines().count(line), 1, text)

	def test_session_start_added_project(self):
		"""A session or agent of an added project gets that handover only: the variable wins, else the folder of the session."""
		self.handover_files()
		cases = (("BETA", {"payload": {"cwd": str(self.beta / "src")}}),	# the payload folder, not the hook process folder
		         ("BETA", {"payload": {"cwd": str(self.beta)}, "source": "compact"}), ("BETA", {"cwd": self.beta}),	# then no folder sent
		         ("ALPHA", {"key": "alpha"}), ("ALPHA", {"key": "alpha", "payload": {"cwd": str(self.beta)}}))
		for mark, kwargs in cases:
			text = self.session_context(**kwargs)
			for other in ("HOME", "ALPHA", "BETA"):
				self.assertEqual("%s_HANDOVER" % other in text, other == mark, (kwargs, text))
			self.assertNotIn("read it when you work", text)

	def test_session_start_none(self):
		"""Home agents and native sub-agents get no handover; a missing handover is no error."""
		self.handover_files()
		for kwargs in ({"key": "home"}, {"payload": {"agent_id": "a1", "cwd": str(self.alpha)}}):
			self.assertNotIn("HANDOVER", self.session_context(**kwargs).upper(), kwargs)
		(self.alpha / "docs" / "handover.md").unlink()
		self.assertIn("[alpha] Handover unavailable at %s" % (self.alpha / "docs" / "handover.md"),
		              self.session_context({"cwd": str(self.alpha)}))
		self.assertIn("HOME_HANDOVER", self.session_context({"cwd": str(self.home)}))

	def assert_handovers(self, mark, **kwargs):
		"""The session gets the handover of MARK and no other; only the home one comes with the lines of the others."""
		text = self.session_context(**kwargs)
		for other in ("HOME", "ALPHA", "BETA"):
			self.assertEqual("%s_HANDOVER" % other in text, other == mark, (kwargs, text))
		self.assertEqual("read it when you work" in text, mark == "HOME", (kwargs, text))

	def test_session_project_is_fixed(self):
		"""The host's project folder decides over the current folder; the variable of the agent over both."""
		self.handover_files()
		for source in ("compact", "clear", "resume"):
			self.assert_handovers("HOME", payload={"cwd": str(self.alpha)}, source=source, hostenv={"CLAUDE_PROJECT_DIR": str(self.home)})
		self.assert_handovers("BETA", payload={"cwd": str(self.home)}, hostenv={"CLAUDE_PROJECT_DIR": str(self.beta / "src")})
		self.assert_handovers("HOME", payload={"cwd": str(self.alpha)}, hostenv={"CLAUDE_PROJECT_DIR": str(self.user)})
		self.assert_handovers("ALPHA", key="alpha", hostenv={"CLAUDE_PROJECT_DIR": str(self.beta)})
		self.assert_handovers("BETA", payload={"cwd": str(self.beta)}, hostenv={"GEMINI_PROJECT_DIR": str(self.alpha)})	# not this host's

	def test_session_master_lock(self):
		"""Without a host variable the master session stays home after a cd; other sessions follow their folder."""
		self.handover_files()
		lock = self.state / "master.json"
		old = lock.read_bytes() if lock.exists() else None
		self.addCleanup(lambda: lock.write_bytes(old) if old is not None else lock.unlink(missing_ok=True))
		write(lock, json.dumps({"name": "boss", "pid": os.getpid(), "session_id": "fixture"}))
		self.assert_handovers("HOME", payload={"cwd": str(self.alpha)}, source="compact")
		self.assert_handovers("ALPHA", payload={"cwd": str(self.alpha), "session_id": "other"}, source="compact")
		self.assert_handovers("ALPHA", payload={"cwd": str(self.alpha)}, hostenv={"CLAUDE_PROJECT_DIR": str(self.alpha)})

	def test_session_start_codex(self):
		"""A Codex SessionStart payload takes CODEX_PROJECT_DIR, never another host's variable."""
		self.handover_files()
		rollout = str(self.home / "sessions/2026/12/22/rollout-2026-12-22T10-00-00-0199-fixture.jsonl")
		for path in (rollout, None):
			with self.subTest(transcript_path=path):
				codex = {"model": "gpt-6", "permission_mode": "default", "transcript_path": path}
				self.assert_handovers("ALPHA", payload=codex, cwd=self.alpha, hostenv={"CLAUDE_PROJECT_DIR": str(self.home)})
				self.assert_handovers("BETA", payload=codex, cwd=self.alpha, hostenv={"CODEX_PROJECT_DIR": str(self.beta)})
		claude = {"transcript_path": str(self.home / "projects/x/fixture.jsonl")}
		self.assert_handovers("BETA", payload=claude, cwd=self.alpha, hostenv={"CLAUDE_PROJECT_DIR": str(self.beta)})

	def test_session_lock_without_session_id(self):
		"""A payload and a lock that both lack a session id do not make the session the master's."""
		self.handover_files()
		self.state.mkdir(parents=True, exist_ok=True)
		lock = self.state / "master.json"
		old = lock.read_bytes() if lock.exists() else None
		self.addCleanup(lambda: lock.write_bytes(old) if old is not None else lock.unlink(missing_ok=True))
		lock.write_text('{"name": "boss", "pid": %d}' % os.getpid())
		self.assert_handovers("ALPHA", payload={"session_id": None}, cwd=self.alpha)

	def test_session_without_lock_file(self):
		"""With no master lock a session without a host variable is placed by its working folder."""
		self.handover_files()
		(self.state / "master.json").unlink(missing_ok=True)
		self.assert_handovers("ALPHA", cwd=self.alpha)

	def test_session_rollout_folder_is_claude(self):
		"""Only the file name of a transcript marks a Codex session, not a folder that contains `rollout-`."""
		self.handover_files()
		claude = {"transcript_path": str(self.home / "-x-rollout-service" / "fixture.jsonl")}
		self.assert_handovers("BETA", payload=claude, cwd=self.home, hostenv={"CLAUDE_PROJECT_DIR": str(self.beta)})

	def change_gpt_provider(self, text):
		"""Append TEXT to the gpt provider of the fixture kit for one test."""
		path = self.kit / "providers" / "gpt.py"
		old = path.read_bytes()
		self.addCleanup(path.write_bytes, old)
		path.write_bytes(old + text.encode())

	def test_session_without_gpt_provider(self):
		"""A broken gpt provider file costs no session its handover."""
		self.handover_files()
		self.change_gpt_provider("\nraise RuntimeError('broken')\n")
		claude = {"transcript_path": str(self.home / "fixture.jsonl")}
		self.assert_handovers("BETA", payload=claude, cwd=self.home, hostenv={"CLAUDE_PROJECT_DIR": str(self.beta)})

	def test_session_choice_error_is_home(self):
		"""An error while the project is chosen ends in the home handover."""
		self.handover_files()
		self.change_gpt_provider("\nPROVIDER.SESSION_KEY_PREFIX = 0\n")
		self.assert_handovers("HOME", payload={"transcript_path": "x.jsonl"}, cwd=self.alpha)

	def test_folder_lookup_passes_missing_folders(self):
		"""A registered or asked folder that does not exist does not end the search for the same folder under another spelling."""
		reg = self.m.PROJECTS
		link = self.user / "beta-link"
		try:
			link.symlink_to(self.beta, target_is_directory=True)
		except OSError:
			self.skipTest("no symlinks")
		self.addCleanup(link.unlink)
		with mock.patch.dict(reg.rows["alpha"], folder=str(self.user / "gone")), mock.patch.object(reg, "of", return_value=None):
			self.assertEqual(reg.on_disk(str(link)), "beta")
			self.assertEqual(reg.on_disk(str(link / "no" / "such")), "beta")

	def test_session_outside_every_project(self):
		"""A session started outside every registered folder is a home session."""
		self.handover_files()
		self.assert_handovers("HOME", payload={"cwd": str(self.user)}, cwd=self.user)

	def hook_with_variable(self, value):
		"""Text of the hook when the agent variable is set to VALUE after the registry is loaded (as in a served hook)."""
		code = ("import json,os,sys; sys.path.insert(0, sys.argv[1]); import master; from smk.session import home; "
		        "assert home.PROJECTS.selected is None; os.environ['SESSION_MASTER_PROJECT_ID'] = sys.argv[2]; "
		        "from smk.hooks import session_start; session_start.session_hook()")
		r = subprocess.run([sys.executable, "-I", "-c", code, str(self.kit), value], cwd=str(self.home), env=self.env, capture_output=True,
		                   text=True, timeout=600, input=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(self.home)}))
		self.assertEqual(r.returncode, 0, r.stderr)
		return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

	def test_session_variable_of_the_call(self):
		"""The agent variable is read on each call, not from the registry built earlier (the server's in a served hook)."""
		self.handover_files()
		text = self.hook_with_variable("beta")
		self.assertIn("BETA_HANDOVER", text)
		self.assertNotIn("HOME_HANDOVER", text)

	def test_session_unknown_variable_is_home(self):
		"""An unknown project id that reaches the hook gets the home handover, not none."""
		self.handover_files()
		self.assertIn("HOME_HANDOVER", self.hook_with_variable("missing"))

	def test_session_other_letter_case(self):
		"""The same folder on disk is the same project."""
		if not os.path.exists(str(self.beta).upper()) or not os.path.samefile(str(self.beta).upper(), self.beta):
			self.skipTest("case-sensitive disk")
		self.handover_files()
		self.assert_handovers("BETA", payload={"cwd": str(self.beta.parent / "BETA" / "SRC")})
		self.assert_handovers("BETA", hostenv={"CLAUDE_PROJECT_DIR": str(self.beta.parent / "Beta")})

	def test_project_named(self):
		"""The path line of another project carries its name, not its key."""
		reg = self.m.PROJECTS
		with mock.patch.dict(reg.rows["beta"], name="Beta Game"):
			self.assertIn("[beta] Beta Game: handover ", reg.handovers("docs/handover.md"))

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
		for field, value in (("hard_rules", ""), ("docs", 3), ("brief_template", " "), ("rules", "one"), ("rules", [""])):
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
			folder = (self.alpha / "docs" if job == "ajob" else self.beta / "handbook") / "agent-status"
			briefs[job] = (folder / "briefs" / ("t%d-%s.md" % (task, job))).read_text(encoding="utf-8")
			self.assertIn("Status file: %s/" % folder.as_posix(), briefs[job])
			row = next(e for e in json.loads((self.state / "procs.json").read_text(encoding="utf-8")) if e["agent"].endswith(job))
			self.assertEqual(Path(row["status"]).parent, folder)
			self.assertFalse(list(self.home.rglob("*%s*.md" % job)), "nothing of this job lies at the home")
		alpha, beta = briefs["ajob"], briefs["bjob"]
		for text in ("ALPHA TEMPLATE", "ALPHA PITFALL", "rules --project alpha --kind code", str(self.alpha / "docs" / "hard-rules.md"),
		             str(self.alpha / "tools"), "holds the registry)"):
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

	def guard(self, tool, inp, key=None, agent=None, cwd=None, job=None):
		"""The built-in PreToolUse reason for one tool call of an agent of project KEY (or of native agent AGENT, or of the started JOB)."""
		raw = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(cwd or self.home), "tool_input": inp}
		if agent:
			raw["agent_id"] = agent
		_, data = self.m.P.normalize_hook_payload(raw)
		procs = [{"kind": "agent", "agent": "t2-bjob", "agent_id": "native-beta", "project_id": "beta"},
		         {"kind": "agent", "agent": "t1-ajob", "project_id": "alpha", "status": "docs/agent-status/t1-ajob.md"}]
		from smk.hooks import before_tool
		with mock.patch.object(self.m.PROJECTS, "selected", key), mock.patch.object(before_tool.running, "read_procs", return_value=procs), \
		     mock.patch.dict(os.environ, {"SMK_AGENT_JOB": job} if job else {}):
			return before_tool._hook_builtin_reason(data)

	def test_write_guard(self):
		"""An agent writes only its own repository and, at home, its registered status file; reads and the master session stay free."""
		a, b, h = self.alpha, self.beta, self.home
		write_file = lambda path: {"file_path": str(path), "content": "x"}  # noqa: E731
		cases = [("Write", write_file(a / "src" / "shared.py"), "alpha", None, a, False),
		         ("Write", write_file(b / "src" / "shared.py"), "alpha", None, a, True),
		         ("Write", write_file(h / "docs" / "agent-status" / "t1-ajob.md"), "alpha", None, a, True),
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
		write(h / "docs" / "agent-status" / "t1-ajob.md", "- started before the project was added\n")
		for name, allowed in (("t1-ajob.md", True), ("t2-bjob.md", False), ("briefs/t1-ajob.md", False)):
			reason = self.guard("Write", write_file(h / "docs" / "agent-status" / name), "alpha", None, a, "t1-ajob")
			self.assertEqual(reason is None, allowed, reason)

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
			self.assertTrue((getattr(self, key) / ".smk" / "db" / "code.sqlite").is_file())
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
		"""Only the briefs of its own jobs were written into a repository (runs last)."""
		for repo, files in self.before.items():
			left = {name: text for name, text in tree(repo).items() if "agent-status/briefs/" not in name.replace("\\", "/") and not name.startswith(".smk")}
			self.assertEqual(left, files, repo)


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
				                   text=True, timeout=600)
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
