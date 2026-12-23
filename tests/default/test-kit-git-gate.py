"""Exercise the home Git hook and master command without invoking Git."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)


class GitGate(unittest.TestCase):
	"""Use an isolated home, a synthetic master claim and real state files."""

	@classmethod
	def setUpClass(cls):
		"""Load the kit with a configured home and no additional projects."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		(kit / "session-master-config.json").write_text('{"git": "deny"}', encoding="utf-8")
		env = mock.patch.dict(os.environ, project.env, clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("gate_master", kit / "master.py")
		cls.handler = staticmethod(next(c.handler for c in cls.m.COMMANDS if c.name == "git-gate"))

	def setUp(self):
		"""Give each test a distinct claim and deterministic process identity."""
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(mock.patch.object(self.m, "session_pid", return_value=123))
		self.stack.enter_context(mock.patch.object(self.m, "owner_state", return_value="alive"))
		self.stack.enter_context(mock.patch.object(self.m, "STATE", tkit.temp_dir("gate-state-")))
		self.m.write_lock(dict(name="master", pid=123, session_id="owner", fence_token=1))

	def open_gate(self, *args):
		"""Invoke the registered command handler with the supplied options."""
		with contextlib.redirect_stdout(io.StringIO()):
			return self.handler("git-gate", ["open", *args])

	def check(self, command, blocked, **extra):
		"""Assert the decision for a shell payload without executing its command."""
		data = dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home), **extra)
		reason = self.m._hook_builtin_reason(data)
		self.assertEqual(bool(reason), blocked, (command, reason))

	def test_policy(self):
		"""Only configured homes guard writes, including with Git global options."""
		self.assertIsNone(self.m.PROJECTS)
		for prefix in ("git ", 'git -C "a folder" ', "/usr/bin/git --no-pager "):
			for args in ("commit", "push", "add .", "reset --hard", "stash", "branch new",
			             "checkout -b new", "tag v", "rebase main", "merge main", "config a.b c", "remote add x y"):
				self.check(prefix + args, True)
			for args in ("status", "diff --stat", "log -1", "show HEAD", "blame x", "rev-parse HEAD",
			             "branch --list", "ls-files", "merge-base a b", "grep pattern", "worktree list", "tag -l",
			             "config --get a.b", "remote -v", "show-ref", "reflog show"):
				self.check(prefix + args, False)
		with mock.patch.dict(self.m.CONFIG, {}, clear=True):
			self.check("git commit", False)
			with self.assertRaises(self.m.KitError):
				self.open_gate()
			self.m.CONFIG["git_guard"] = True
			self.check("git commit", True)

	def test_registry(self):
		"""The home setting works alongside a separate folder's stricter policy."""
		from smk.project.registry import Registry
		other = self.home.parent / "other"
		reg = Registry(str(self.home), self.m.STATE, {"projects": {"other": {"folder": str(other), "git": "deny"}}})
		with mock.patch.object(self.m, "PROJECTS", reg):
			with mock.patch.dict(self.m.CONFIG, {}, clear=True):
				self.check("git commit", False)
				self.check('git -C "../other" commit', True)
			self.check("git commit", True)
			self.check("git -C . status", False)
			self.open_gate()
			self.check('git -C "../other" commit', True)
			self.check("git --no-pager -C. commit", False)

	def test_what_runs(self):
		"""The calls that the shell makes count, in brackets, substitutions and texts for a shell too, not the word git in other places."""
		for command in ("echo $(git commit)", "echo `git commit`", "echo \"$(git push)\"", "x=$(git add .)", "git log $(git commit)", "cat <<E\n$(git commit)\nE", "bash -c 'git commit'", "eval 'git push'", "echo commit | xargs git", "xargs git commit < f",
		                "env git commit", "A=1 git commit", "nice git commit", "flock l git push", "(git commit)", "{ git commit; }", "if true; then git commit; fi", "G=git; $G commit", "find . -exec git commit \\;", "git $X", "sh <<E\ngit push\nE", "echo 'a\ngit commit"):
			self.check(command, True)
			self.open_gate()
			self.check(command, True)	# a permit is for a call that stands alone
		for command in ("git commit > log", "git commit < f", "git commit -F - <<E\nx\nE", "git commit &", "git commit | cat"):
			self.check(command, True)
		self.check("git commit", False)
		for command in ("grep git commit.txt", "echo git commit", "grep -rn 'git push' docs", "rg git x", "python3 x.py --tool git commit", "type git push", "for c in git ls; do which $c; done", "echo 'git add x'", "cat > n.md <<'E'\ngit commit\n$(git push)\nE"):
			self.check(command, False)

	def test_arguments(self):
		"""Invalid lifetimes and scopes cannot grant access."""
		for args in (("--minutes", "0"), ("--minutes", "-1"), ("--minutes", "bad"), ("--for", "add")):
			self.assertIsNotNone(self.open_gate(*args))
			self.check("git commit", True)

	def test_one_use(self):
		"""Only a matching standalone command spends the permit. Logs omit its arguments."""
		self.open_gate()
		for cmd in ("git push", "git add x", "git commit && git push", "git commit;git commit",
		            "git commit & git commit", "git commit\ngit push", "git -C .. commit", "git commit -m $(git push)",
		            "git --git-dir=../other commit", "git -C . -C .. commit"):
			self.check(cmd, True)
		self.check("git status", False)
		self.check('git -C . commit -m "private; message"', False)
		self.check("git commit", True)
		self.open_gate("--for", "push")
		self.check("git commit", True)
		self.check("git push", False)
		self.check("git push", True)
		self.open_gate("--for", "both")
		self.check("git push", False)
		self.check("git commit", True)
		log = (Path(self.m.STATE) / "git-gate.jsonl").read_text(encoding="utf-8")
		self.assertNotIn("private", log)
		self.assertEqual([json.loads(line)["event"] for line in log.splitlines()[-6:]], ["open", "used"] * 3)

	def test_state_errors(self):
		"""A damaged permit or unavailable audit log must leave writes blocked."""
		state = Path(self.m.STATE)
		(state / "git-gate.json").write_text("{", encoding="utf-8")
		self.check("git commit", True)
		(state / "git-gate.jsonl").mkdir()
		with self.assertRaises(OSError):
			self.open_gate()
		self.assertFalse((state / "git-gate.json").exists())
		self.check("git commit", True)

	def test_expiry(self):
		"""The deadline is exclusive and expiry is recorded without a background timer."""
		with mock.patch("time.time", return_value=1000):
			self.open_gate("--minutes", "2")
		with mock.patch("time.time", return_value=1120):
			self.check("git commit", True)
		log = (Path(self.m.STATE) / "git-gate.jsonl").read_text(encoding="utf-8")
		self.assertEqual(json.loads(log.splitlines()[-1])["event"], "expired")

	def test_owner(self):
		"""Agents, other sessions and successor masters cannot use another claim's permit."""
		with mock.patch.object(self.m, "session_pid", return_value=456), self.assertRaises(self.m.KitError):
			self.open_gate()
		with mock.patch.object(self.m, "read_lock", return_value=None), self.assertRaises(self.m.KitError):
			self.open_gate()
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="agent"), self.assertRaises(self.m.KitError):
			self.open_gate()
		self.open_gate()
		self.check("python3 -I master.py git-gate open", True, agent_id="agent")
		self.check("git commit", True, agent_id="agent")
		self.check("git commit", True, session_id="other")
		self.check("git commit", False, session_id="owner")
		self.open_gate()
		self.m.write_lock(dict(name="next", pid=123, fence_token=42))
		self.check("git commit", True)

	def test_commit_starts_git_detached(self):
		"""The git and ssh of git-commit have no terminal to prompt on: their own session on POSIX, no console on Windows; nothing is started."""
		from smk.session import git_commit
		done = git_commit.subprocess.CompletedProcess([], 0, b"", b"")
		for platform in ("linux", "win32"):
			with self.subTest(platform=platform), mock.patch.object(git_commit.PC, "PLATFORM", platform), \
			     mock.patch.object(git_commit.shutil, "which", return_value="git"), \
			     mock.patch.object(git_commit.subprocess, "run", return_value=done) as run:
				git_commit._Repository(str(self.home)).run("status")
				kwargs = run.call_args.kwargs
				if platform == "linux":
					self.assertIs(kwargs.get("start_new_session"), True)
				else:
					flags = kwargs.get("creationflags", 0)
					self.assertTrue(flags & 0x00000008, "DETACHED_PROCESS")
					self.assertFalse(flags & 0x00000010, "CREATE_NEW_CONSOLE")


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])
