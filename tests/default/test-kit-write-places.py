"""Where agents may write inside a project: docs, tools, the folder table, the code folders, and the places the master allows for a time."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
tkit.load("master")	# puts the package smk of this checkout on the path
from smk.base.errors import KitError, UnknownProject  # noqa: E402
from smk.cli import session_commands, table  # noqa: E402
from smk.hooks import before_tool  # noqa: E402
from smk.project.record import Project  # noqa: E402
from smk.session import file_locks, git_gate, home, master_lock, processes, write_places  # noqa: E402

AGENT = {"agent_id": "a"}


class Places(unittest.TestCase):
	"""Real Project records over temporary folders: a home, and two added projects beside it."""

	def setUp(self):
		"""Folders with some content, no agent variables, and an own state folder."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = root = Path(tmp.name).resolve()
		for name in ("local/docs", "local/tools", "local/src", "one/docs", "one/src/deep", "two", "state", "work"):
			(root / name).mkdir(parents=True)
		(root / "one" / "README.md").touch()
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(mock.patch.dict(os.environ))
		for name in (*git_gate.AGENT_ENV, "SESSION_MASTER_RAG_DIR"):
			os.environ.pop(name, None)
		self.use()

	def use(self, one=None, projects=True, **config):
		"""Make a home with the settings CONFIG, whose project `one` has the extra settings ONE, the one of this process."""
		if projects:
			config["projects"] = {"one": dict({"folder": "../one"}, **(one or {})), "two": {"folder": "../two"}}
		place = self.root / "local"
		record = Project(str(place), str(place / "session-master-kit"), config, str(self.root / "state"))
		for name, value in (("PROJECT_RECORD", record), ("PROJECT", record.path), ("REPO", record.path), ("CONFIG", record.config),
		                    ("STATE", record.state), ("PROJECTS", record.registry)):
			self.stack.enter_context(mock.patch.object(home, name, value))

	def verdicts(self, base, allowed=(), refused=()):
		"""Check the paths ALLOWED and REFUSED, relative to the folder BASE."""
		for path in allowed:
			self.assertIsNone(write_places.refused(str(self.root / base / path)), path)
		for path in refused:
			self.assertIn("project %s" % {"local": "home"}.get(base, base), write_places.refused(str(self.root / base / path)) or "", path)

	def hook(self, tool, cwd="one", agent=AGENT, locked=None, **inputs):
		"""The answer of the hook rules to a call of TOOL in the folder CWD while another job claims the path LOCKED."""
		locks = {file_locks.norm_lock_path(str(locked)): {"owner": "other", "pid": 1, "session_id": "z"}} if locked else {}
		with mock.patch.object(file_locks, "read_file_locks", return_value=locks):
			return before_tool._tool_restriction(dict(tool_name=tool, tool_input=inputs, cwd=str(self.root / cwd), session_id="s", **agent), None) or ""

	def test_without_setting(self):
		"""What lies in the root stays writable, docs and tools always, a new entry in the root is refused; outside nothing is checked."""
		for projects in (True, False):
			self.use(projects=projects)
			self.assertIsNone(write_places.refused(str(self.root / "local2" / "x.py")))
			self.verdicts("local", ("src/new/x.py", "docs/x.md", "tools/new.py", ""), ("x.py", "new/x.py", "docs/../x.py", "Docs2/x"))
		self.use()
		self.verdicts("one", ("README.md", "src/x.py", "tools/jobs/T1/x.py"), ("notes.md", "scripts/x.py"))
		self.verdicts("two", ("docs/x.md", "tools/x.py"), ("src/x.py",))
		self.assertIsNone(write_places.refused(str(self.root / "work" / "x.txt")))
		self.assertIsNone(write_places.refused(str(self.root / "elsewhere")))

	def test_setting(self):
		"""write_folders names the code folders, also as patterns, for the home and for each added project on its own."""
		self.use(one={"write_folders": ["src/deep", "lib-*", "*.md"]}, write_folders=["src"])
		self.verdicts("local", ("src/x.py", "docs/x.md", "tools/x.py"), ("lib-a/x.py", "README.md"))
		self.verdicts("one", ("src/deep/x.py", "lib-a/x/y.py", "NEW.md", "docs/a/b.md"), ("src/x.py", "lib/x.py", "x.txt", "other/NEW.txt"))
		self.verdicts("two", (), ("src/x.py",))
		self.use(write_folders=["lib"])
		self.verdicts("local", ("lib/x.py",), ("src/x.py",))
		self.use(one={"write_folders": ["*"]}, projects=True)
		self.verdicts("one", ("anything/x", "x.txt"))
		self.use(one={"write_folders": []})
		self.verdicts("one", ("docs/x.md",), ("src/x.py", "README.md"))
		self.use(projects=False, write_folders=["src"])
		self.verdicts("local", ("src/x.py", "tools/x"), ("lib/x.py",))
		with self.assertRaises(ValueError):
			self.use(one={"write_folders": "src"})
			home.PROJECTS.folder("one")

	def test_folder_table(self):
		"""A place of the folder table is writable wherever the project puts it, and so is a docs folder of another name."""
		self.use(one={"folders": {"tasks": "work/tasks", "jobs": "scripts/jobs"}, "docs": "documentation", "write_folders": []})
		self.verdicts("one", ("work/tasks/x.md", "scripts/jobs/T1/x.py", "documentation/x.md"), ("work/x.md", "scripts/x.py", "docs/x.md"))

	def test_links_and_letter_case(self):
		"""A link counts as the place it leads to; letter case counts as on this system."""
		(self.root / "one" / "docs" / "out").symlink_to(self.root / "one")
		(self.root / "work" / "in").symlink_to(self.root / "one" / "src")
		self.use(one={"write_folders": ["src"]})
		self.verdicts("one", (), ("docs/out/x.py",))
		self.assertIsNone(write_places.refused(str(self.root / "work" / "in" / "x.py")))
		self.assertIn("y.py is outside", write_places.refused(str(self.root / "work" / "in" / ".." / "y.py")) or "")
		self.assertIn("y.py is outside", self.hook("Bash", "work", command="touch in/../y.py"))
		folded = write_places.PC.path_key("A") == write_places.PC.path_key("a")
		self.assertEqual(write_places.refused(str(self.root / "one" / "DOCS" / "x.md")) is None, folded)

	def test_docs_link_outside(self):
		"""A documentation folder that is a link out of the project switches neither the check of places nor the file locks off."""
		(self.root / "work" / "docs").mkdir()
		for cwd, projects in (("one", True), ("local", False)):
			docs = self.root / cwd / "docs"
			for link in (docs / "designs", docs):
				if link == docs:
					(docs / "designs").unlink()
					docs.rmdir()
				link.symlink_to(self.root / "work" / "docs", target_is_directory=True)
				self.use(projects=projects)
				self.assertIn("a new entry in the root", self.hook("Write", cwd, file_path="x.py"), link)
				self.assertEqual(self.hook("Write", cwd, file_path="src/x.py"), "", link)
				self.assertIn("claimed by other", self.hook("Write", cwd, locked=self.root / cwd / "src" / "x.py", file_path="src/x.py"), link)

	def test_worktree(self):
		"""A work copy below .claude/worktrees is checked like the project."""
		(self.root / "one" / ".claude" / "worktrees" / "w" / "src").mkdir(parents=True)
		tree = ".claude/worktrees/w/"
		self.verdicts("one", (tree + "src/x.py", tree + "docs/x.md"), (tree + "x.py", tree + "new/x.py"))

	def test_is_agent(self):
		"""The host's mark or a variable of the agent start makes an agent; a plain session is none."""
		self.assertFalse(write_places.is_agent({"session_id": "s"}))
		self.assertTrue(write_places.is_agent(AGENT))
		self.assertTrue(write_places.is_agent({"agentId": "a"}))
		for name in git_gate.AGENT_ENV:
			with mock.patch.dict(os.environ, {name: "x"}):
				self.assertTrue(write_places.is_agent({}), name)

	def test_hook(self):
		"""Edits, patches and shell writes of an agent are checked; the master is not, and neither are reads."""
		new = str(self.root / "one" / "x.py")
		for projects, cwd in ((True, "one"), (False, "local")):
			self.use(projects=projects)
			for tool, inputs in (("Write", {"file_path": str(self.root / cwd / "x.py")}), ("Edit", {"file_path": "x.py"}),
			                     ("NotebookEdit", {"notebook_path": "x.ipynb"}), ("Bash", {"command": "echo 1 > x.txt"}),
			                     ("apply_patch", {"command": "*** Begin Patch\n*** Update File: src/a\n*** Move to: x.py\n"})):
				self.assertIn("a new entry in the root", self.hook(tool, cwd, **inputs), (tool, projects))
				self.assertEqual(self.hook(tool, cwd, agent={}, **inputs), "", (tool, projects))
			self.assertEqual(self.hook("Write", cwd, file_path="src/x.py"), "")
			self.assertEqual(self.hook("Bash", cwd, command="cat x.txt; mkdir -p src/new"), "")
			self.assertEqual(self.hook("Read", cwd, file_path=new), "")
		self.assertIn("only the master", self.hook("Bash", command='python3 -I k/master.py write-allow x "y"'))

	def test_shell_targets(self):
		"""Written paths of a command line; quoted text, here-documents, variables and unknown folders give nothing."""
		(self.root / "one" / "src" / "d").mkdir()
		one = str(self.root / "one")
		for command, expected in (
				("echo a > x", ["x"]), ("echo a >> 'a b'", ["a b"]), ("ls 2> err &> all", ["err", "all"]), ("ls 2>&1", []), ("ls >&2", []),
				("cat < in > out", ["out"]), ("a | tee -a t1 t2", ["t1", "t2"]), ("x 2>/dev/null", ["/dev/null"]),
				("mkdir -p a/b c", ["a/b", "c"]), ("mkdir -m 755 a", ["a"]), ("touch -t 202601010000 f", ["f"]), ("chmod +x f", ["f"]),
				("cp a b src", ["src/a", "src/b"]), ("cp a new", ["new"]), ("mv -f src/a/ .", ["a"]), ("cp a", []), ("rm -rf old README.md", ["README.md"]),
				("rsync -e ssh a b", ["b"]), ("FOO=1 touch f", ["f"]), ("/usr/bin/touch f", ["f"]), ("touch -- -f", ["-f"]),
				("cd src && touch f; cd d; touch g", ["src/f", "src/d/g"]), ("(cd src; touch f); touch g", ["src/f", "g"]), ("cd /tmp && touch f", ["/tmp/f"]),
				("cd $X && touch f", []), ("touch $X/f 'a*' f", ["f"]), ("echo 'a > b'", []), ('echo "x > y; touch z"', []), ("grep '>' f", []),
				("cat <<'EOF' > out\ntouch a\nb > c\nEOF\ntouch d", ["out", "d"]), ("cat <<-X\n\ta > b\n\tX\ntouch d", ["d"]),
				("touch a # don't > b\ntouch c", ["a", "c"]), ("touch a \\\n b; find . \\; >c", ["a", "b", "c"]), ("touch a#b 'c;d'", ["a#b", "c;d"]), ("python3 -c 'open(1)' x", []), ("echo 'unclosed > x", []), ("", [])):
			want = [os.path.normpath(os.path.join(one, p)) for p in expected]
			self.assertEqual([os.path.normpath(p) for p in write_places.shell_targets(command, one)], want, command)

	def test_shell_forms(self):
		"""A write is seen behind keywords and wrapper commands, in functions, inner commands and texts for a shell; harmless signs are no write."""
		one = str(self.root / "one")
		for group, commands, expected in (
				("keywords", ("if true; then touch f; fi", "for i in 1; do touch f; done", "{ touch f; }", "! touch f", "function g { touch f; }",
				              "g() { touch f; }", "case x in x) touch f;; esac"), ["f"]),
				("wrappers", ("nice -n 20 touch f", "env -u B A=1 touch f", "nohup touch f", "command touch f", "exec touch f", "sudo -u me touch f",
				              "time touch f", "timeout -k 9 5 touch f", "ls | xargs -n 1 touch f"), ["f"]),
				("inner commands", ("echo $(touch f)", 'echo "a $(echo "$(touch f)") b"', "echo `touch f`", "diff <(touch f) x"), ["f"]),
				("texts for a shell", ("bash -c 'touch f'", "sh -ec 'echo x > f'", "bash -o pipefail -c 'touch f'", "eval 'touch f'"), ["f"]),
				("folder options", ("cp -t . src/f", "cp src/f --target-directory=.", "install -d f", "install -dm 755 f", "ln -s /tmp/f"), ["f"]),
				("folders", ("pushd src; touch ../f", "pushd src; popd; touch f", "cd src; cd -; touch f"), ["f"]),
				("a number as name", ("mkdir 2026 > /dev/null", "touch 2026 2>/dev/null"), ["/dev/null", "2026"]),
				("another machine", ("rsync -a docs/ host:dir/", "rsync -a docs/ me@host:~/dir/", "rsync -a docs/ rsync://host/m/"), []),
				("comparisons", ("[[ 3 > 2 ]] && ls", "(( 3 > 2 ))", "echo $((3>2))", 'echo "$(( (3) > 2 ))"'), []),
				("nothing to remove", ("rm -f f", "rmdir f", "unlink f"), []),
				("only named", ("command -v touch f", "bash f.sh touch f", "echo '$(touch f)'"), [])):
			want = [os.path.normpath(os.path.join(one, p)) for p in expected]
			for command in commands:
				self.assertEqual([os.path.normpath(p) for p in write_places.shell_targets(command, one)], want, (group, command))

	def test_permit_command(self):
		"""An agent cannot run write-allow, however it is written; a search for the word is free."""
		run = "python3 -I k/master.py "
		for command in (run + "write-allow x y", run + "\\\n write-allow x y", run + 'write-"allow" x y', run + "'write'-allow x y", run + "write\\-allow x y",
		                "bash -c '" + run + "write-allow x y'", "echo $(" + run + "write-allow x y)", "a=write-allow; " + run + "$a x y",
		                "sh <<E\n" + run + "write-allow x y\nE", "echo write-allow x y | xargs " + run, run + "write-allow x \"y", "grep a b; " + run + "write-allow x y"):
			self.assertIn("only the master", self.hook("Bash", command=command), command)
		for command in (run + "t-list | grep write-allow", "grep -rn write-allow k/master.py", run + "t-list"):
			self.assertEqual(self.hook("Bash", command=command), "", command)

	def test_permit_text(self):
		"""A command that only mentions write-allow in a text runs; one that can run the text is refused."""
		run = "python3 -I k/master.py write-allow x y"
		note = "ask the master: master.py write-allow x"
		for command in ('echo "%s" >> docs/agent-status/job.md' % note, "printf '%%s\\n' '%s' > docs/n.md" % note, "echo '%s' | tee -a docs/n.md" % note,
		                "cat > docs/n.md <<'E'\nmaster.py write-allow \"PATH\"\nE", "cat <<-E | tee docs/n.md\n\t%s\n\tE\n" % note,
		                "d=docs; cat >> $d/n.md <<E\nIt's ${USER}: %s\nE\nwc -l $d/n.md" % run, 'git log --grep "master.py write-allow" | head -3',
		                "git -C . log --grep='%s' 2>&1" % run, 'git commit -m "%s"' % note,
		                "git commit -m \"$(cat <<'EOF'\nGuard: (%s) is master only\n\nIt's `quoted`.\nEOF\n)\"" % run, "cd k && echo '%s' # why" % run):
			self.assertFalse(write_places.permits_itself(command), command)
			if "git commit" not in command:	# agents have no commit: another rule
				self.assertEqual(self.hook("Bash", command=command), "", command)
		for command in ("A=1 " + run, "env A=1 " + run, "bash <<E\n%s\nE" % run, "cat <<E | sh\n%s\nE" % run, "python3 - <<'E'\n%s\nE" % run,
		                "echo '%s' | sh" % run, "eval '%s'" % run, 'echo "$(%s)"' % run, "echo `%s`" % run, "cat <<E\n$(%s)\nE" % run,
		                "echo $((%s) ; (true))" % run, "echo >(%s)" % run, "echo '%s' > x.sh; sh x.sh" % run, "echo '%s' > x.sh; ./x.sh" % run,
		                "cat > e.py <<'E'\nrun = '%s'\n%s\nE\npython3 e.py" % (run, run), "cat() { sh; }; cat <<E\n%s\nE" % run, "echo $'\\''; %s; echo \"'\"" % run,
		                "cat <<E\n%s\n" % run, "GIT_EXTERNAL_DIFF='x; %s' git diff; %s" % (run, run), "export P='%s'; git log" % run, "git -c core.pager='%s' log" % run,
		                "git grep -O'%s' x" % run, "git bisect run %s" % run, "echo '%s' > .git/hooks/pre-commit; git commit -m x" % run,
		                "rg --pre sh x; echo %s | sh" % run, "printf -v 'a[$(%s)]' x" % run, "[ -v 'a[$(%s)]' ]" % run, "echo ${x:-`%s`}" % run):
			self.assertIn("only the master", self.hook("Bash", command=command), command)

	def master(self, **lock):
		"""A live master claim by this session."""
		for owner, name, value in ((processes, "session_pid", lambda: 123), (processes, "owner_state", lambda lock: "alive"),
		                           (master_lock, "GUARD", str(self.root / "state" / "guard")),
		                           (master_lock, "read_lock", lambda: dict({"name": "m", "pid": 123, "fence_token": 1}, **lock))):
			self.stack.enter_context(mock.patch.object(owner, name, value))

	def command(self, *args):
		"""(result, output) of master.py write-allow ARGS."""
		out = io.StringIO()
		with contextlib.redirect_stdout(out):
			res = session_commands.cmd_write_allow("write-allow", list(args))
		return res, out.getvalue()

	def test_permit(self):
		"""A permit holds for one place of one project until its time is over or it is ended, and lifts no other rule."""
		self.master()
		self.assertIn("extra in project one until", self.command("extra", "asked for", "--project", "one")[1])
		self.verdicts("one", ("extra/x.py", "extra"), ("extra2/x.py", "x.py"))
		self.verdicts("local", (), ("extra/x.py",))
		self.assertEqual(self.hook("Write", file_path="extra/x.py"), "")
		with mock.patch.dict(os.environ, SESSION_MASTER_PROJECT_ID="two"), contextlib.ExitStack() as self.stack:
			self.use()
			self.assertIn("agent of project two cannot write", self.hook("Write", "two", file_path=str(self.root / "one" / "extra" / "x.py")))
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.assertIn("[one] extra until", self.command()[1])
		self.assertEqual([r["project"] for r in write_places.permits(time.time() + 23 * 3600)], ["one"])
		self.assertEqual(write_places.permits(time.time() + 25 * 3600), [])
		self.assertEqual(self.command("extra", "--remove", "--project", "one")[1], "Permit ended.\n")
		self.assertEqual(self.command("extra", "--remove", "--project", "one")[1], "No permit for that path.\n")
		self.verdicts("one", (), ("extra/x.py",))
		self.command(str(self.root / "one" / "a" / "b"), "full path", "--hours", "0.5")
		self.verdicts("one", ("a/b/x",), ("a/x",))
		self.command("a/b", "again", "--project", "one")
		self.command("top.txt", "home file")
		self.verdicts("local", ("top.txt",), ("top2.txt",))
		self.assertEqual([(r["project"], r["reason"]) for r in write_places.permits()], [("one", "again"), ("home", "home file")])
		self.assertEqual(sorted(os.listdir(self.root / "one")), ["README.md", "docs", "src"], "nothing is created in the project")
		for args in (("x",), ("x", "r", "more"), ("--bad", "r"), ("x", "r", "--hours", "soon"), ("--remove",)):
			self.assertIs(self.command(*args)[0], table.NO_MATCH, args)
		for args in (("x", " "), ("x", "r", "--hours", "0"), ("x", "r", "--hours", "nan"), (".", "r"), ("../work/x", "r"), ("../two/x", "r", "--project", "one")):
			with self.assertRaises(KitError, msg=args):
				self.command(*args)
		with self.assertRaises(UnknownProject):
			self.command("x", "r", "--project", "three")
		self.use(projects=False)
		self.command("single", "r")
		self.verdicts("local", ("single/x",), ("other/x",))
		with self.assertRaises(UnknownProject):
			self.command("x", "r", "--project", "one")

	def test_permit_is_the_masters(self):
		"""Without a live claim, in another session and in an agent's process nothing is allowed or ended."""
		self.master()
		self.command("extra", "asked for")
		for name in git_gate.AGENT_ENV:
			with mock.patch.dict(os.environ, {name: "x"}), self.assertRaisesRegex(KitError, "write-allow is master-only"):
				self.command("other", "r")
		with mock.patch.object(master_lock, "read_lock", return_value=None):
			for args in (("other", "r"), ("extra", "--remove")):
				with self.assertRaisesRegex(KitError, "write-allow requires a live master claim"):
					self.command(*args)
		self.master(pid=5, lstart="x")
		with self.assertRaises(KitError):
			self.command("other", "r")
		self.assertEqual([r["path"] for r in write_places.permits()], ["extra"])

	def test_damaged_file(self):
		"""A permit file that cannot be read allows nothing and is no error."""
		place = self.root / "state" / write_places.ALLOWED
		for text in ("", "[]", '{"rows": 5}', '{"rows": [1, {"project": "one", "path": "x"}, {"until": "9", "project": "one", "path": "x"}]}'):
			place.write_text(text)
			self.assertEqual(write_places.permits(), [], text)
			self.verdicts("one", (), ("x/y",))


class Installed(unittest.TestCase):
	"""The hook and the command of an installed kit."""

	def test_hook_process(self):
		"""master.py hook refuses the write of a started agent (its variables only) and names the way out."""
		project = tkit.temp_project()
		kit = Path(tkit.copy_kit(os.path.join(project.proj, "session-master-kit")))
		data = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": project.proj, "session_id": "s",
		                   "tool_input": {"file_path": os.path.join(project.proj, "stray.txt"), "content": ""}})
		for extra, code in (({}, 0), ({"SMK_AGENT_JOB": "job"}, 2)):
			rc, _, err = tkit.run_script(kit / "master.py", "hook", env=dict(project.env, **extra), cwd=project.proj, stdin=data)
			self.assertEqual(rc, code, err)
		self.assertIn('stray.txt is a new entry in the root of project home', err)
		self.assertIn('master.py write-allow "stray.txt" "REASON"', err)
		rc, out, err = tkit.run_script(kit / "master.py", "write-allow", "x", "reason", env=project.env, cwd=project.proj)
		self.assertNotEqual(rc, 0, out)
		self.assertNotIn("Traceback", err)
		for config in ({"folders": {"taks": "docs/x"}, "write_folders": "src"}, {"folders": ["docs"], "write_folders": [1]}):	# wrong: named, the rest works
			(kit / "session-master-config.json").write_text(json.dumps(config))
			rc, _, err = tkit.run_script(kit / "master.py", "t-list", env=project.env, cwd=project.proj)
			self.assertEqual((rc, err.count("WARNING: configuration: "), "write_folders" in err, "Traceback" in err), (0, 1, True, False), err)
			rc, _, err = tkit.run_script(kit / "master.py", "hook", env=dict(project.env, SMK_AGENT_JOB="job"), cwd=project.proj, stdin=data)
			self.assertEqual(rc, 2, err)

	def test_wrong_guard_settings(self):
		"""A wrong value of a setting that the guards read is named once; the built-in protection stays."""
		project = tkit.temp_project()
		kit = Path(tkit.copy_kit(os.path.join(project.proj, "session-master-kit")))
		(Path(project.proj).parent / "beside").mkdir(exist_ok=True)

		def call(path):
			data = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": project.proj, "session_id": "s", "agent_id": "a",
			                   "tool_input": {"file_path": os.path.join(project.proj, path), "content": ""}})
			return tkit.run_script(kit / "master.py", "hook", env=dict(project.env, SMK_AGENT_JOB="job"), cwd=project.proj, stdin=data)

		for name, value in (("protected_files", 5), ("protected_files", "docs/x.md"), ("protected_files", [5]), ("handover_file", 5),
		                    ("master_only_commands", 5), ("master_only_commands", ["("]), ("master_only_commands", ["(?i)make"]), ("private_marker", 5),
		                    ("task_categories", 5), ("question_categories", True),
		                    ("tooling", {"tasks_file": 5}), ("tooling", {"questions_file": None}), ("tooling", {"status_dir": [5], "briefs_dir": True})):
			(kit / "session-master-config.json").write_text(json.dumps({"projects": {"beside": {"folder": "../beside"}}, name: value}))
			for path in ("docs/open-tasks.md", "../beside/src/x.py", "stray.txt"):
				rc, _, err = call(path)
				self.assertEqual((rc, "Traceback" in err), (2, False), (name, value, path, err))


if __name__ == "__main__":
	unittest.main()
