"""Git writes of the master in the further repositories of `git_write_repos`: each allowed and each refused form, without invoking Git."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

ALLOWED = ("add -A", "add --all", "add -u", "add --update", "add .", "add a.txt src/b.txt", "add -- -odd", "add -A -- src",
           "commit -m text", "commit -m 'one; two & (three) $x'", 'commit -m "first line\nsecond!"', "commit -m title -m body",
           "commit -F message.txt", "commit -q -F /tmp/message.txt", "commit -q -F message.txt", "commit --quiet -m text",
           "commit -m text -q", "commit -m -q", "push origin main", "push origin HEAD:refs/heads/main")
REFUSED = (
    # other options and refspecs
    "push --force", "push -f", "push --force-with-lease", "push --force-with-lease=main", "push --force-if-includes", "push --no-verify",
    "push --mirror", "push --tags", "push --delete origin main", "push -d origin main", "push origin :main", "push origin +main",
    "push origin +HEAD:refs/heads/main", "push origin other", "push upstream main", "push origin main other", "push -u origin main",
    "push origin", "push", "commit -q", "commit -q --amend -m t", "add -- ''", "commit", "commit --amend -m t", "commit --amend", "commit -m t --no-verify", "commit -n -m t", "commit -am t",
    "commit -a -m t", "commit -mt", "commit --message=t", "commit -F -", "commit -F a -F b", "commit -m", "add", "add -f x", "add --force x",
    "add -Af", "add -p", "add --chmod=+x x", "add ''",
    # other subcommands and settings
    "branch new", "reset --hard", "stash", "checkout main", "tag v1", "merge main", "rebase main", "config a.b c", "remote add x y",
    "rm x", "clean -fd", "-c core.hooksPath=x commit -m t", "--git-dir x commit -m t",
    # chains, nesting, redirects, substitutions, expansions
    "push; ls", "push && ls", "push || ls", "push | cat", "push &", "push\nls", "push > log", "push 2>&1", "commit -F - < f",
    "commit -m $(date)", "commit -m `date`", 'commit -m "$(date)"', 'commit -m "`date`"', 'commit -m "$HOME"', 'commit -m "a\\"b"',
    "commit -m $X", "push $X", "push {origin,main}", "add *", "add ?", "add [ab]", "add ~/x", "add =git", "commit -m a\\ b",
    "commit -m 'open", "push # note", "commit -m \u201cx; ls\u201d", "commit -m \u201cx\u201d", "commit -m a\0b")

PUSH = "push origin main"
PLAIN = ("[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n\tignorecase = true\n"
         "\tprecomposeunicode = true\n\tsymlinks\n# note\n[remote \"origin\"]\n\turl = git@host.invalid:a/b.git\n"
         "\tfetch = +refs/heads/*:refs/remotes/origin/*\n[branch \"main\"]\n\tremote = origin\n\tmerge = refs/heads/main\n"
         "\tvscode-merge-base = origin/main\n[user]\n\tname = A B\n\temail = a\n[gc]\n\tauto = 0\n[maintenance]\n\tauto = false\n")
# (config added to PLAIN, what the refusal names)
HARMFUL = tuple(("[%s]\n\t%s = x\n" % (section, key), "%s.%s" % (section.split()[0], key.lower())) for section, key in (
    ("push", "followTags"), ("push", "default"), ("push", "recurseSubmodules"), ("submodule", "recurse"), ("remote", "pushDefault"),
    ("core", "sshCommand"), ("core", "hooksPath"), ("core", "worktree"), ("core", "fsmonitor"), ("extensions", "worktreeConfig"),
    ("gc", "recentObjectsHook"))) + (
    ('[filter "x"]\n\tclean = x\n', "filter.x.clean"),
    ('[remote "origin"]\n\treceivepack = x\n', "remote.origin.receivepack"), ('[remote "origin"]\n\tpushurl = y\n', "remote.origin.pushurl"),
    ('[remote "origin"]\n\tmirror = true\n', "remote.origin.mirror"), ('[remote "origin"]\n\tpush = +refs/*:refs/*\n', "remote.origin.push"),
    ("[include]\n\tpath = x\n", "include.path"), ('[remote "o"]\n\turl = ext::sh -c x\n', "remote.o.url"),
    ('[remote "o"]\n\turl = "ext::sh x"\n', "remote.o.url"), ('[remote "o"]\n\turl = helper://x\n', "remote.o.url"),
    ('[remote "origin"] mirror\n', "line"), ("[core] sshCommand = x\n", "line"), ("[core]\n\tbare = false \\\n", "line"),
    ("# a\r[core]\n", "line"))


class GitRepos(unittest.TestCase):
    """A home with `"git": "commit"`, one listed repository and a synthetic master claim."""

    @classmethod
    def setUpClass(cls):
        project = tkit.temp_project()
        cls.home = Path(project.proj).resolve()
        kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
        cls.settings = kit / "session-master-config.json"
        cls.registered = Path(tkit.temp_dir("repos-project-")).resolve()
        (cls.registered / ".git").mkdir(parents=True)
        (cls.registered / ".git" / "config").write_text(PLAIN, encoding="utf-8")
        cls.settings.write_text(json.dumps({"git": "commit", "projects": {"other": {"folder": str(cls.registered)}}}), encoding="utf-8")
        cls.plain_settings = cls.settings.read_text(encoding="utf-8")
        for folder in (cls.home, cls.home.parent):	# the home and a folder around it look like repositories
            if not (folder / ".git").exists():
                (folder / ".git").mkdir()
                (folder / ".git" / "config").write_text(PLAIN, encoding="utf-8")
                if folder != cls.home:
                    cls.addClassCleanup(shutil.rmtree, folder / ".git")
        env = mock.patch.dict(os.environ, project.env, clear=True)
        env.start()
        cls.addClassCleanup(env.stop)
        cls.m = tkit.load_path("repos_master", kit / "master.py")

    def listed(self, value, **more):
        """Write VALUE as the list, and the settings MORE, into the settings file of the kit folder."""
        data = dict(json.loads(self.plain_settings), **more)
        if value is not None:
            data["git_write_repos"] = value
        self.settings.write_text(json.dumps(data), encoding="utf-8")

    def repository(self, name, config=PLAIN):
        folder = self.root / name
        (folder / ".git").mkdir(parents=True)
        (folder / ".git" / "config").write_text(config, encoding="utf-8")
        return folder

    def setUp(self):
        self.root = Path(tkit.temp_dir("repos-")).resolve()
        self.repo, self.other = self.repository("listed"), self.repository("other")
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(self.m, "session_pid", return_value=123))
        self.stack.enter_context(mock.patch.object(self.m, "owner_state", return_value="alive"))
        self.stack.enter_context(mock.patch.object(self.m, "STATE", tkit.temp_dir("repos-state-")))
        self.listed([str(self.repo)])
        self.addCleanup(self.listed, None)
        self.m.write_lock(dict(name="master", pid=123, session_id="owner", fence_token=1))

    def reason(self, command, **extra):
        data = dict(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home), session_id="owner"), **extra)
        return self.m._hook_builtin_reason(data)

    def call(self, args, folder=None):
        return 'git -C "%s" %s' % (folder or self.repo, args)

    def check(self, command, allowed, **extra):
        self.assertEqual(not self.reason(command, **extra), allowed, (command, self.reason(command, **extra)))

    def test_allowed(self):
        for args in ALLOWED:
            self.check(self.call(args), True)
            self.check("git -C %s %s\n" % (self.repo, args), True)	# as the release calls it: no quotes around the folder

    def test_refused_forms(self):
        for args in REFUSED:
            self.check(self.call(args), False)

    def test_refused_commands(self):
        repo = str(self.repo)
        for command in ("cd %s && git push" % repo, "cd %s; git push" % repo, "git -C %s push; git -C %s push" % (repo, repo),
                        "env git -C %s push" % repo, "GIT_DIR=x git -C %s push" % repo, "bash -c 'git -C %s push'" % repo,
                        "/usr/bin/git -C %s push" % repo, "git --no-pager -C %s push" % repo, "git -C%s push" % repo,
                        "git -C %s -C sub push" % repo, "git -C %s -C %s push" % (self.other, repo), "(git -C %s push)" % repo,
                        "echo $(git -C %s push)" % repo, "git -C ../%s/listed push" % self.root.name, "git -C ~ push",
                        "git --work-tree %s commit -m x" % repo, "git --git-dir %s commit -m x" % repo):
            self.check(command, False)

    def test_folders(self):
        self.check(self.call(PUSH, self.other), False)
        (self.repo / "sub").mkdir()
        self.check(self.call(PUSH, self.repo / "sub"), False)
        os.symlink(self.other, self.repo / "out")
        self.check(self.call(PUSH, self.repo / "out"), False)
        self.listed([str(self.repo / "out")])	# a listed link is not followed
        self.check(self.call(PUSH, self.repo / "out"), False)
        self.check(self.call(PUSH, self.other), False)
        for folder in (self.home, self.home.parent, self.registered):
            self.listed([str(folder)])
            self.check(self.call(PUSH, folder), False)

    def test_folder_that_cannot_be_looked_at(self):
        self.check(self.call(PUSH), True)
        with mock.patch.object(os.path, "samefile", side_effect=OSError("no access")):
            self.check(self.call(PUSH), False)

    def test_folder_through_a_link(self):
        os.symlink(self.repo, self.root / "alias")
        self.check(self.call(PUSH, self.root / "alias"), False)
        os.symlink(self.root, self.root / "up")
        self.check(self.call(PUSH, self.root / "up" / "listed"), False)
        self.listed([str(self.root / "up" / "listed")])
        self.check(self.call(PUSH), False)

    def test_relative_folder(self):
        old = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old)
        self.check("git -C listed " + PUSH, False, cwd=str(self.root))

    def test_home_in_another_letter_case(self):
        other = self.home.parent / self.home.name.swapcase()
        if not other.exists():
            self.skipTest("this disk tells letter cases apart")
        self.listed([str(other)])
        self.check(self.call(PUSH, other), False)

    def test_harmful_repository_settings(self):
        config = self.repo / ".git" / "config"
        for text, named in HARMFUL:
            config.write_bytes((PLAIN + text).encode())
            for args in ("add -A", "commit -m t", PUSH):
                self.assertIn(named, self.reason(self.call(args)) or "", (text, args))
        config.write_bytes(b"\xef\xbb\xbf" + PLAIN.replace("\n", "\r\n").encode())
        self.check(self.call(PUSH), True)

    def test_repository_files(self):
        store = self.repo / ".git"
        (store / "hooks").mkdir()
        (store / "hooks" / "pre-push.sample").write_text("x", encoding="utf-8")
        self.check(self.call(PUSH), True)
        (store / "hooks" / "pre-push").write_text("x", encoding="utf-8")
        self.assertIn(".git/hooks/pre-push", self.reason(self.call(PUSH)) or "")
        (store / "hooks" / "pre-push").unlink()
        (store / "config.worktree").write_text("", encoding="utf-8")
        for args in ("add -A", PUSH):
            self.assertIn(".git/config.worktree", self.reason(self.call(args)) or "")
        (store / "config.worktree").unlink()
        (store / "commondir").write_text("x", encoding="utf-8")
        self.check(self.call(PUSH), False)
        plain = self.root / "plain"
        plain.mkdir()
        linked = self.root / "linked"
        linked.mkdir()
        os.symlink(self.other / ".git", linked / ".git")
        for folder in (plain, linked):
            self.listed([str(folder)])
            self.check(self.call(PUSH, folder), False)

    def test_who(self):
        push = self.call(PUSH)
        self.check(push, False, agent_id="worker")
        self.check(push, False, session_id="someone else")
        with mock.patch.dict(os.environ, {"SMK_AGENT_JOB": "job"}):
            self.check(push, False)
        with mock.patch.object(self.m, "session_pid", return_value=456):
            self.check(push, False)
        self.listed(None, guard_whitelist=["git (stash|tag x)", "a("])	# the user allows the master two whole commands
        self.check("git tag x", True)
        self.assertIn("'a('", self.reason("git tag x; git stash") or "")
        for who in ({"agent_id": "worker"}, {"session_id": "someone else"}):
            self.check("git tag x", False, **who)
        self.m.write_lock(dict(pid=123, session_id="owner", fence_token=2))	# elected, no claim
        self.check(push, False)
        os.remove(self.m.LOCK)
        with mock.patch.object(self.m, "repo_sessions", return_value=[]):
            self.check(push, False)

    def test_environment_and_policy(self):
        push = self.call(PUSH)
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
            with mock.patch.dict(os.environ, {name: "x"}):
                self.check(push, False)
        for changes in ({"git": "deny"}, {"git": "read-only"}, {"git": None, "git_guard": True}, {"git_guard": "read-only"}):
            with mock.patch.dict(self.m.CONFIG, changes):
                self.check(push, False)
        self.listed(None)
        self.check(push, False)

    def test_wrong_value_is_named(self):
        for value in (str(self.repo), [str(self.repo), "relative"], [str(self.repo), 5], {"a": str(self.repo)}):
            self.listed(value)
            self.assertIn("git_write_repos: expected a list of absolute folder paths", self.reason(self.call(PUSH)) or "", value)

    def test_list_in_the_claude_folder_is_ignored(self):
        self.listed(None)
        with mock.patch.dict(self.m.CONFIG, {"git_write_repos": [str(self.repo)]}):	# as merged from .claude/
            self.check(self.call(PUSH), False)

    def test_agents_cannot_add_a_settings_file(self):
        (self.home / ".claude").mkdir(exist_ok=True)
        text = '{"git": "commit", "git_write_repos": ["/x"]}'
        for folder in (".claude", "session-master-kit", ".Claude"):
            for name in ("session-master-config.json", "session-master.json", "session-master.example.json"):
                path = self.home / folder / name
                if path == self.settings or folder == ".Claude" and not path.parent.exists():
                    continue
                for data in (dict(tool_name="Write", tool_input={"file_path": str(path), "content": text}),
                             dict(tool_name="Bash", tool_input={"command": "echo x > %s/%s" % (folder, name)})):
                    data.update(cwd=str(self.home), agent_id="worker")
                    self.assertIn("git setting", self.m._hook_builtin_reason(data) or "", (folder, name, data["tool_name"]))

    def test_agents_cannot_change_the_list(self):
        path = str(self.home / "session-master-kit" / "session-master-config.json")
        current = json.loads(self.settings.read_text(encoding="utf-8"))
        for changes, refused in (({"git_write_repos": ["/x"]}, True), ({"guard_whitelist": ["x"]}, True), ({"other": 1}, False)):
            text = json.dumps(dict(current, **changes))
            data = dict(tool_name="Write", tool_input={"file_path": path, "content": text}, cwd=str(self.home), agent_id="worker")
            self.assertEqual("git setting" in (self.m._hook_builtin_reason(data) or ""), refused, text)


if __name__ == "__main__":
    unittest.main()
