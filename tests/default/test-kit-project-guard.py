"""The write guard between a home and two added projects: an agent writes its own project, and in another one only the status file it is
registered with; the task and question lists and the history copies belong to the master everywhere. File tools, shell commands, links, letter
case, wildcards and work copies. The hook rules run in this process on real folders and real Project records."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
tkit.load("master")	# puts the package smk of this checkout on the path
from smk.agents import workdirs  # noqa: E402
from smk.hooks import before_tool  # noqa: E402
from smk.project.record import Project  # noqa: E402
from smk.session import file_locks, git_gate, home, master_lock  # noqa: E402

STATUS = "docs/agent-status/"
FOLDED = home.PC.path_key("A") == home.PC.path_key("a")	# letter case does not count on this system


class Guard(unittest.TestCase):
	"""Folders `local` (the home), `one` and `two` with a status file of every job, lists, history copies and code."""

	def setUp(self):
		"""Make the folders and register the jobs."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = root = Path(tmp.name).resolve()
		for name in ("local", "one", "two"):
			for file in ("src/x.py", STATUS + "other.md", STATUS + "briefs/other.md", "docs/open-tasks.md", "docs/open-questions.md", "docs/notes.md"):
				self.file(name, file)
			self.file(name, "docs/history/history-0001.jsonl" if name == "local" else "docs/tasks/history/history-0001.jsonl")
			self.file(name, "docs/history/old.md" if name == "local" else "docs/tasks/history/old.md")
			self.file(name, "docs/tasks/open-tasks.md")
		self.file("local", STATUS + "t1-start.md")	# registered for `one`, started before its status files had a folder of their own
		self.file("one", STATUS + "t2-moved.md")	# registered for the home, which `one` was then
		for name in ("state", "work", "local/.state"):
			(root / name).mkdir()
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(mock.patch.dict(os.environ))
		for name in (*git_gate.AGENT_ENV, "SESSION_MASTER_RAG_DIR"):
			os.environ.pop(name, None)
		self.master = None	# who holds the master lock, for master_blocks()
		self.patch(master_lock, "master_blocks", lambda *a, **k: self.master)
		self.patch(file_locks, "read_file_locks", lambda **k: {})
		self.jobs = [self.job("t1-start", "one", "id1"), self.job("t2-moved", "home", "id2"), self.job("other", "two", "id3"),
		             self.job("t4-new", "one", "id4", status=str(root / "one" / STATUS / "t4-new.md"))]
		self.patch(before_tool.running, "read_procs", lambda: self.jobs)
		self.use()

	def patch(self, owner, name, value):
		"""Replace NAME of OWNER until the end of the test."""
		self.stack.enter_context(mock.patch.object(owner, name, value))

	def file(self, project, name):
		"""Make the file NAME in PROJECT."""
		path = self.root / project / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(name)
		return path

	def job(self, name, project, agent_id, **fields):
		"""A registry entry; its status path is relative as in entries of the time before the added projects."""
		return dict(dict(kind="agent", agent=name, agent_id=agent_id, project_id=project, status=STATUS + name + ".md"), **fields)

	def use(self, one=None, selected=None, state="state", history=True, projects=True, **config):
		"""Take a home with the settings CONFIG, whose project `one` has the extra settings ONE. SELECTED = the project variable of the caller."""
		if projects:
			config["projects"] = {"one": dict({"folder": "../one", "write_folders": ["*"]}, **(one or {})), "two": {"folder": "../two", "write_folders": ["*"]}}
		place = self.root / "local"
		config.setdefault("tooling", {})["project_history"] = history
		config.setdefault("write_folders", ["*"])	# where files go inside a project is another rule
		with mock.patch.dict(os.environ, {"SESSION_MASTER_PROJECT_ID": selected} if selected else {}):
			record = Project(str(place), str(place / "session-master-kit"), config, str(self.root / state))
			registry = record.registry	# it reads the variable now
		for name, value in (("PROJECT_RECORD", record), ("PROJECT", record.path), ("REPO", record.path), ("CONFIG", record.config), ("STATE", record.state),
		                    ("PROJECTS", registry), ("TOOLING", dict(home.TOOLING, **{"agent_cache_dir": None, **config["tooling"]}))):
			self.patch(home, name, value)

	def answer(self, tool, inputs, agent=None, cwd="one"):
		"""The reason why the hook refuses a call of TOOL by the agent with the id AGENT (None: a session), or an empty text."""
		data = dict(tool_name=tool, tool_input=inputs, cwd=str(self.root / cwd), session_id="s", **({"agent_id": agent} if agent else {}))
		return before_tool._tool_restriction(home.P.normalize_hook_payload(dict(data, hook_event_name="PreToolUse"))[1], None) or ""

	def check(self, kind, *targets, agent=None, cwd="one"):
		"""Every one of TARGETS, a path for the Write tool or a shell command with a blank in it, gets an answer of KIND: foreign, protected or free."""
		for target in targets:
			target = str(target)
			text = self.answer(*(("Bash", {"command": target}) if " " in target else ("Write", {"file_path": target, "content": ""})), agent=agent, cwd=cwd)
			got = "foreign" if "cannot write" in text else "protected" if "only by the master session" in text or "only the kit writes there" in text else text or "free"
			self.assertEqual(got, kind, (target, text))

	# ---- the registered status file ----
	def test_status_file_of_a_job_from_before(self):
		"""An agent of an added project whose status file still lies at the home writes that one there and nothing else."""
		at_home = self.root / "local" / STATUS
		self.check("free", at_home / "t1-start.md", "echo a >> ../local/docs/agent-status/t1-start.md", "tee -a %s/t1-start.md" % at_home, "sed -i '' 's/a/b/' %s/t1-start.md" % at_home,
		           "cp ../work/t1-start.md %s/" % at_home, "cd ../local/docs && echo a > agent-status/../agent-status/t1-start.md", "mkdir -p %s; date >> %s/t1-start.md" % (at_home, at_home),
		           "python3 -c \"open('%s/t1-start.md', 'a')\"" % at_home, "cat %s/other.md" % at_home, "cp %s/other.md a.md" % at_home, "ln -s %s/other.md a.md" % at_home, agent="id1")
		self.check("foreign", at_home / "other.md", at_home / "new.md", at_home / "briefs" / "t1-start.md", at_home / "briefs" / "other.md", self.root / "local" / "src" / "x.py", at_home / "archive" / "t1-start.md",
		           at_home / "t1-start.md.bak", "echo a >> %s/other.md" % at_home, "rm %s/t1-*.md" % at_home, "rm -rf %s" % at_home, "cp a.md %s/" % at_home, "mv %s/other.md ." % at_home, "ln %s/other.md a.md" % at_home,
		           "ln -s %s l; echo a > l/other.md" % at_home, "mv %s ../work/x" % at_home, "cp -r . %s" % at_home, "mkdir %s/new" % at_home, "touch %s/{t1-start,other}.md" % at_home, agent="id1")
		self.assertIn("agent of project one cannot write %s, which belongs to project home." % (self.root / "local" / "x"), self.answer("Write", {"file_path": str(self.root / "local" / "x")}, "id1"))

	def test_status_file_after_the_switch(self):
		"""An agent registered for the home whose status file lies in an added project now goes on writing it, known by its id, its job or its project."""
		one = self.root / "one"
		allowed = (one / STATUS / "t2-moved.md", "echo a >> %s/t2-moved.md" % (one / STATUS))
		refused = (one / STATUS / "other.md", one / STATUS / "t4-new.md", one / "src" / "x.py", one / "docs" / "t2-moved.md", "echo a > %s/new.md" % (one / STATUS))
		self.check("free", *allowed, self.root / "local" / "src" / "x.py", self.root / "local" / STATUS / "t2-moved.md", agent="id2", cwd="local")
		self.check("foreign", *refused, agent="id2", cwd="local")
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="t2-moved"):
			self.check("free", *allowed, cwd="local")
			self.check("foreign", *refused, cwd="local")
			self.use(selected="home")
			self.check("free", *allowed, cwd="local")
			self.check("foreign", *refused, cwd="local")
			self.use(selected="two")
			self.check("free", *allowed, self.root / "two" / "src" / "x.py", cwd="two")
			self.check("foreign", *refused, self.root / "local" / "src" / "x.py", cwd="two")

	def test_absolute_status_path(self):
		"""An entry with an absolute path is the normal one of an added project; from another project it is that file only."""
		self.jobs.append(self.job("t5", "two", "id5", status=str(self.root / "one" / STATUS / "t5.md")))
		self.check("free", self.root / "one" / STATUS / "t5.md", self.root / "one" / STATUS / ".." / "agent-status" / "t5.md", agent="id5", cwd="two")
		self.check("foreign", self.root / "one" / STATUS / "t4-new.md", agent="id5", cwd="two")
		self.check("free", self.root / "one" / STATUS / "t4-new.md", self.root / "one" / STATUS / "other.md", self.root / "one" / STATUS / "briefs" / "x.md", agent="id4")
		self.check("foreign", self.root / "local" / STATUS / "t4-new.md", agent="id4")

	def test_status_path_that_is_no_status_file(self):
		"""A link, a place outside the status folders, a name that two projects have, and an entry without a path give nothing away."""
		own = self.root / "one" / STATUS / "t2-moved.md"
		own.unlink()
		own.symlink_to(self.root / "one" / "src" / "x.py")
		self.check("foreign", own, self.root / "one" / "src" / "x.py", "echo a > %s" % own, agent="id2", cwd="local")
		own.unlink()
		for path in ("one/src/x.py", "one/docs/agent-status/briefs/other.md", "one/docs/agent-status/archive/2026-12/t.md"):
			self.jobs[1] = self.job("t2-moved", "home", "id2", status=str(self.root / path))
			self.check("foreign", self.root / path, agent="id2", cwd="local")
		for project in ("one", "two"):
			self.file(project, STATUS + "t6.md")
		self.jobs[1] = self.job("t6", "home", "id2")
		with contextlib.redirect_stderr(io.StringIO()) as err:
			self.check("foreign", self.root / "one" / STATUS / "t6.md", self.root / "two" / STATUS / "t6.md", agent="id2", cwd="local")
		self.assertEqual(err.getvalue(), "", "the refusal is the only line")
		self.jobs[1] = self.job("t2-moved", "home", "id2", status=None)
		self.check("foreign", self.root / "one" / STATUS / "t2-moved.md", agent="id2", cwd="local")
		self.jobs[1] = dict(self.jobs[1], project_id=None)
		self.check("foreign", self.root / "one" / "src" / "x.py", agent="id2", cwd="local")

	def test_which_entry(self):
		"""The newest entry of the agent counts, its id before its job, and only entries of agents."""
		self.jobs.append(self.job("t2-moved", "two", "id2", status=STATUS + "x.md"))
		self.check("foreign", self.root / "one" / STATUS / "t2-moved.md", self.root / "local" / "src" / "x.py", agent="id2")
		self.check("free", self.root / "two" / "src" / "x.py", agent="id2")
		self.jobs.append(dict(self.job("t2-moved", "one", "id2"), kind="proc"))
		self.check("free", self.root / "two" / "src" / "x.py", agent="id2")
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="t1-start"):
			self.check("free", self.root / "two" / "src" / "x.py", agent="id2")	# a registered helper of a job
			self.check("free", self.root / "one" / "src" / "x.py", agent="unknown")	# any other helper counts as the job
			self.check("foreign", self.root / "two" / "src" / "x.py", agent="unknown")
		self.check("free", self.root / "two" / "src" / "x.py", self.root / "one" / "src" / "x.py", agent="unknown")
		self.check("free", self.root / "two" / "src" / "x.py", self.root / "one" / "src" / "x.py")

	# ---- every way to write ----
	def test_shell_writes_into_another_project(self):
		"""Each command that writes, moves or removes something in another project is refused, also with a wrapper, a wildcard or from above."""
		self.check("foreign", *(c.replace("T", "../two") for c in (
			"echo a > T/src/x.py", "echo a 2>>T/n", "tee T/n < a", "cp a T/src", "cp a T/src/", "cp -t T/src a", "cp --target-directory=T/src a", "mv a T/n", "mv T/src/x.py .", "mv T ../gone", "rm -f T/src/x.py", "rm T/src/*", "rm ../t*/src/x.py",
			"rm -rf ../t[w]o", "rm -rf ../*", "rm -rf ..", "rm {a,T/src/x.py}", "ln T/src/x.py a", "cp -l T/src/x.py a", "ln -s T l; rm l/src/x.py", "install a T/n", "rsync -a ./ T/", "rsync -a .. ../", "touch T/n", "mkdir -p T/n", "rmdir T/src", "truncate -s0 T/src/x.py",
			"chmod 600 T/src/x.py", "unlink T/src/x.py", "dd if=a of=T/n", "sed -i 's/a/b/' T/src/x.py", "perl -pi -e 's/a/b/' T/src/x.py", "patch -p1 -d T < p", "cd T && patch -p1 < p", "tar xf a.tar -C T", "unzip a.zip -d T",
			"cd ../two; echo a > n", "(cd T/src && rm x.py)", "cd T && cd src && rm x.py", "D=T; rm $D/src/x.py", "for f in a T/src/x.py; do rm $f; done", "sh -c 'rm T/src/x.py'", "sudo env A=1 rm T/src/x.py", "bash <<E\nrm T/src/x.py\nE",
			"find T -name '*.py' -delete", "find T/src -exec rm {} +", "find T -type f | xargs rm", "echo T/src/x.py | xargs rm", "if true; then rm T/src/x.py; fi", "true && rm T/src/x.py", "a=$(rm T/src/x.py)", "echo \"$(rm T/src/x.py)\"",
			"find T -name '*.py' |\n  xargs rm", "ls T/src/*.py | # all\n\txargs rm -f", "tar czf T/x.tgz src", "patch -o T/n src/x.py p", "rsync -a --remove-source-files T/src/ src/", "python3 -c \"open('T/n', encoding='utf-8', mode='w')\"",
			"python3 -c \"open('T/n', newline='', mode='w')\"", "python3 -c \"open('T/n', 'w')\"", "python3 - <<E\nfrom pathlib import Path\nPath('T/src/x.py').write_text('')\nE")), agent="id1")
		with mock.patch.dict(os.environ, PLACE="../two"):
			self.check("foreign", "rm $PLACE/src/x.py", agent="id1")
		self.assertIn("cannot write", self.answer("apply_patch", {"command": "*** Begin Patch\n*** Update File: src/x.py\n*** Move to: ../two/src/x.py\n"}, "id1"))
		self.assertIn("cannot write", self.answer("NotebookEdit", {"notebook_path": "../two/x.ipynb"}, "id1"))

	def test_unknown_parts_of_a_path(self):
		"""An unknown part of a path is a wildcard, and an operand that a command prints counts by the paths this command names."""
		self.check("foreign", *(c.replace("T", "../two") for c in (
			"rm -rf T/$DIR", "echo x > T/out-$(date +%s).log", "echo x > T/log-$$.txt", "mkdir -p T/run-$(date +%s)", "tee T/$(hostname).log < a", "touch T/src/x$RANDOM.py", "cp a.py T/src/$NAME.py", "rm $(find T -name '*.py')", "rm $(echo T/src/x.py)",
			"rm `ls T/src/x.py`", "mv $(ls T/src/*.py) .", "for i in $(seq 3); do echo a > T/src/f$i; done", "for f in $(ls T/src); do rm T/src/$f; done", "while read f; do rm \"T/src/$f\"; done < list", "cd T && for f in $(ls src); do rm src/$f; done",
			"cd T/$X && rm x.py", "cd T; cd ../one; cd - && rm src/x.py", "echo a > ../local/docs/agent-status/other-$(date +%s).md", "cp x.md ../local/docs/agent-status/briefs/$J.md")), agent="id1")
		self.check("protected", "for f in $(ls docs/tasks); do rm docs/tasks/$f; done", "rm $(ls docs/tasks/*.md)", "rm $(find docs -name 'open-*.md')", "echo a > docs/tasks/open-$K.md", "echo a > docs/tasks/history/history-$N.jsonl",
		           "echo a > docs/tasks/history/$N.jsonl", "cp a docs/tasks/history/history-000$N.jsonl", agent="id1")
		self.check("free", "echo a > docs/note-$(date +%s).md", "echo a > docs/$X.md", "mkdir -p docs/$X/$Y", "rm $X; rm \"$X/src/x.py\"", "rm $(cat list)", "echo $(ls ../two) > src/n", "cp $(find ../two -name '*.py') src/", "cd ../two && ls; cd - ; rm src/x.py",
		           "rm docs/tasks/history/$N.md", agent="id1")

	def test_what_a_copy_brings(self):
		"""Into the history copy and over a list nothing is copied or unpacked that has such a name or is not known; other files pass."""
		self.file("work", "tasks/history/history-0002.jsonl")
		self.file("work", "more/open-tasks.md")
		for name in ("a.md", "b.md"):
			self.file("work", "out/" + name)
		for name, folder in (("h", "tasks/history"), ("m", "more"), ("o", "out")):
			shutil.make_archive(str(self.root / "work" / name), "tar", self.root / "work" / folder)
			shutil.make_archive(str(self.root / "work" / name), "zip", self.root / "work" / folder)
			self.file("work", name + ".diff").write_text("".join("--- a/%s\n+++ b/%s\n" % (n, n) for n in os.listdir(self.root / "work" / folder)))
		for agent, cwd, lists in (("id1", "one", "docs/tasks"), ("id2", "local", "docs"), (None, "one", "docs/tasks")):
			self.master = "another session"
			self.file("work", "deep.diff").write_text("--- /dev/null\n+++ b/%s/history/history-0002.jsonl\n" % lists)
			copy = lists + "/history"
			self.check("protected", *(c.replace("H", copy).replace("L", lists) for c in (
				"cp -r ../work/tasks/. L/", "rsync -a ../work/tasks/ L/", "rsync -a ../work/tasks/history/ H", "mv ../work/tasks/history L/", "cp ../work/tasks/history/*2.jsonl H/", "cp ../work/tasks/history/* H", "cp $(find ../work -name '*.jsonl') H/",
				"tar xf ../work/h.tar -C H", "unzip ../work/h.zip -d H", "patch -p1 -d H < ../work/h.diff", "tar xf none.tar -C H", "cat x | tar x -C H", "curl u | patch -d H", "curl u | patch -p1 -d L", "tar xf none.tar", "patch -p1 < ../work/deep.diff", "cp ../work/more/* L/", "tar xf ../work/m.tar -C L", "unzip -o ../work/m.zip -d L",
				"cd L && patch -p1 -i ../../../work/m.diff" if lists == "docs/tasks" else "patch -p1 -d L < ../work/m.diff")), agent=agent, cwd=cwd)
			self.check("free", *(c.replace("H", copy).replace("L", lists) for c in (
				"cp ../work/out/*.md L/", "mv ../work/out/*.md L/", "rsync -a ../work/out/*.md L", "cp -r ../work/out/* L/", "cp ../work/out/* H/", "cp ../work/out/a*.md docs/", "cp -r ../work/out L/", "tar xf ../work/o.tar -C H", "unzip ../work/o.zip -d L",
				"patch -p1 -d L < ../work/o.diff", "cp ../work/$X.md src/", "tar xf none.tar -C src", "diff -u src/x.py ../work/x.py | patch -p1", "diff a b > ../work/new.diff; patch -p1 < ../work/new.diff", "patch --version | head -2", "cp H/*.jsonl ../work/")), agent=agent, cwd=cwd)

	def test_link_behind_a_wildcard(self):
		"""A wildcard that fits a link into another project."""
		(self.root / "work" / "link").symlink_to(self.root / "two")
		(self.root / "one" / "lnk1").symlink_to(self.root / "two")
		self.check("foreign", "rm ../work/li*/src/x.py", "cp a ../work/li*/src/x.py", "echo a > lnk*/src/x.py", "rm */src/x.py", agent="id1")
		self.check("free", "rm ../work/k*/src/x.py", "rm lnk*", "rm -rf ../work/li*", agent="id1")

	def test_damaged_text(self):
		"""What stands before a part that the shell cannot read is checked."""
		for end in ("cat <<a=(", "x \0", "${"):
			self.check("foreign", "echo x > ../two/n\n" + end, agent="id1")
			self.check("protected", "rm docs/tasks/open-tasks.md\n" + end, agent="id1")

	def test_project_that_is_not_registered(self):
		"""An agent registered for a project that is gone works as one without a project; an older name of a project leads to it."""
		self.jobs += [self.job("t7", "removed", "id7"), self.job("t8", "older name", "id8")]
		self.use(one={"aliases": ["older name"]})
		self.check("free", "docs/notes.md", "echo a > src/n", agent="id7", cwd="local")
		self.check("protected", "docs/open-tasks.md", agent="id7", cwd="local")
		self.check("free", "src/x.py", "echo a > src/n", agent="id8")
		self.check("foreign", "../two/src/x.py", self.root / "local" / "src" / "x.py", agent="id8")

	def test_what_stays_free(self):
		"""Reading another project, writing the own one and places outside every project."""
		(self.root / "work" / "T").mkdir()
		self.check("free", *(c.replace("T", "../two") for c in (
			"cat T/src/x.py", "cp T/src/x.py src/", "cp -r T/src ../work/", "grep a T/src/x.py > src/n", "find T -name x", "diff T/src/x.py src/x.py", "sed -n 1p T/src/x.py", "tar czf a.tgz T/src", "patch --dry-run -d T", "python3 -c \"open('T/src/x.py').read()\"",
			"ln -s T/src l", "rsync -a T/src/ src/", "echo 'rm T/src/x.py'", "echo a > src/T.txt", "cat <<E > src/n\nrm T/src/x.py\nE", "mkdir -p T/src", "rm src/x.py", "rm -rf src docs/notes.md", "cd ../work && rm -rf ./*", "ssh h 'rm %s/two/x'" % self.root, "touch src/a[1].txt")), agent="id1")
		self.check("free", self.root / "work" / "x", self.root / "one" / "src" / "[id].tsx", agent="id1")

	def test_links_and_letter_case(self):
		"""A link or another spelling of a folder leads to the same project."""
		(self.root / "work" / "l").symlink_to(self.root / "two")
		(self.root / "one" / "docs" / "l").symlink_to(self.root / "local" / STATUS)
		self.check("foreign", self.root / "work" / "l" / "src" / "x.py", "echo a > ../work/l/n", "rm -rf ../work/l/src", self.root / "one" / "docs" / "l" / "other.md", "cd docs/l && touch other.md", agent="id1")
		self.check("free", self.root / "one" / "docs" / "l" / "t1-start.md", "echo a > docs/l/t1-start.md", agent="id1")
		if FOLDED:
			self.check("foreign", self.root / "TWO" / "src" / "x.py", "rm ../Two/SRC/x.py", "rm -rf ../TW*", self.root / "LOCAL" / "docs" / "Agent-Status" / "other.md", agent="id1")
			self.check("free", self.root / "LOCAL" / "docs" / "Agent-Status" / "T1-START.md", "echo a >> ../Local/docs/agent-status/t1-Start.md", self.root / "ONE" / "src" / "x.py", agent="id1")
			self.check("protected", self.root / "ONE" / "docs" / "Open-Tasks.md", "echo a > DOCS/tasks/HISTORY/History-0001.jsonl", agent="id1")

	def test_further_repository(self):
		"""A separate repository permits reads but refuses a direct write even with commit enabled."""
		os.environ["MORE"] = str(self.root / "work")
		self.use(one={"repos": [{"path": "$MORE", "git": "commit"}]})
		self.assertIn("git policy for one", self.answer("Bash", {"command": "git -C ../work add ."}, cwd="local"))
		self.assertEqual(self.answer("Bash", {"command": "git status"}, cwd="work"), "")
		self.assertIsNone(home.PROJECTS.on_disk(str(self.root / "work")))
		self.use(projects=False, repos=[{"path": "$MORE", "git": "deny"}])
		self.assertIn("git policy for home", self.answer("Bash", {"command": "git add ."}, cwd="work"))
		self.assertEqual(self.answer("Bash", {"command": "git status"}, cwd="work"), "")

	def test_git_at_the_home(self):
		"""The home's files are not changed with git either by an agent of another project."""
		for command, refused in (("git -C ../local checkout -- src/x.py", True), ("cd ../local && git stash", True), ("git -C ../local log", False), ("git -C ../local diff src/x.py", False), ("cd ../local; echo add | xargs git", True),
		                         ("cd ../local; bash -c 'git stash'", True), ("echo $(git -C ../local stash)", True), ("echo `git -C ../local stash`", True), ("cd ../local; grep git commit.txt; echo git add", False)):
			self.assertEqual("git policy for home" in self.answer("Bash", {"command": command}, "id1"), refused, command)
		self.assertEqual(self.answer("Bash", {"command": "git checkout -- src/x.py"}, "id2", cwd="local"), "", "its own agents: as before")
		self.assertEqual(self.answer("Bash", {"command": "git checkout -- src/x.py"}, cwd="local"), "")

	# ---- lists and history copies ----
	def test_lists_and_history_are_the_masters(self):
		"""In every project: file tools, redirects, rename, copies into the folder, and what lies above; for agents and for other sessions."""
		self.use(one={"protected_files": ["docs/secret.md"]})
		self.master = "another session"
		history = {"local": "docs/history", "one": "docs/tasks/history"}
		for project, agent in (("one", "id1"), ("local", "id2"), ("one", None), ("local", None)):
			folder, tasks = history[project], os.path.dirname(history[project])
			lists = ("docs/open-tasks.md", "docs/open-questions.md") if project == "local" else ("docs/tasks/open-tasks.md", "docs/tasks/open-questions.md")
			self.check("protected", *lists, folder + "/history-0001.jsonl", folder + "/history-0002.jsonl", folder + "/.gitattributes", "echo a >> " + lists[0], "sed -i '' 's/a/b/' " + lists[1],
			           "echo a >> %s/history-0001.jsonl" % folder, "cp ../work/history-0002.jsonl %s/" % folder, "cp a %s/history-0002.jsonl" % folder, "mv %s ../work/h" % folder, "mv %s/history-0001.jsonl a" % folder,
			           "rm -rf " + folder, "rm -rf " + tasks, "rm %s/*" % folder, "rm %s/history-000?.jsonl" % folder, "rm -rf docs", "rm -rf ./*", "mv docs d2", "find docs -name '*.jsonl' -delete", "find . -type f -delete", "ln %s a" % lists[0],
			           "ln -s %s l; echo > l/history-0001.jsonl" % folder, "python3 -c \"open('%s', 'w')\"" % lists[0], "cd %s && truncate -s0 history-0001.jsonl" % folder, "rm %s" % lists[0].replace("open-", "*-"), agent=agent, cwd=project)
			self.check("free", folder + "/old.md", folder + "/note.md", "cat %s/history-0001.jsonl" % folder, "cp %s/history-0001.jsonl a" % folder, "rm %s/old.md" % folder, "docs/notes.md", "find . -name __pycache__ -exec rm -rf {} +", "find docs -name '*.tmp' -delete",
			           "rsync -a ../work/ docs/", "grep a %s > src/n" % lists[0], agent=agent, cwd=project)
		self.check("protected", "docs/secret.md", "echo a > docs/secret.md", agent="id1")
		(self.root / "work" / "tasks" / "history").mkdir(parents=True)
		(self.root / "work" / "tasks" / "history" / "history-0001.jsonl").touch()
		self.check("protected", "cp -r ../work/tasks docs/", "rsync -a ../work/ docs/", "rsync -a --delete ../work/src/ docs/", agent="id1")
		self.check("foreign", self.root / "two" / "docs" / "tasks" / "history" / "history-0001.jsonl", self.root / "local" / "docs" / "open-tasks.md", agent="id1")
		self.assertIn("BLOCKED (agent)", self.answer("Write", {"file_path": "docs/tasks/open-tasks.md"}, "id1"))
		self.assertIn("Master is another session", self.answer("Write", {"file_path": str(self.root / "two" / "docs" / "tasks" / "open-tasks.md")}))

	def test_agent_known_by_its_job(self):
		"""An agent that only the variable of its start names is no master either, whoever holds the lock."""
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="t2-moved"):
			self.check("protected", "docs/open-tasks.md", "echo a > docs/open-tasks.md", cwd="local")
			self.check("foreign", "echo a > docs/open-tasks.md; rm ../one/src/x.py", "rm ../one/src/x.py; echo a > docs/open-tasks.md", cwd="local")

	def test_ledger_outside_every_project(self):
		"""A protected file of the home that lies elsewhere is protected there too."""
		self.patch(before_tool.guarded, "PROTECTED_FILES", ("../work/ledger.jsonl",))
		self.master = "another session"
		self.check("protected", self.root / "work" / "ledger.jsonl", "echo a >> ../work/ledger.jsonl", "rm -rf ../work/ledger.jsonl.history",
		           "echo a > ../work/ledger.jsonl.history/x", "rm ../work/ledger.jsonl.history/x", "rm ../work/ledger.jsonl.hist*/x", agent="id1")
		self.check("protected", "echo a > ../work/ledger.jsonl.history/x", "rm ../work/ledger.jsonl.history/x", "rm ../work/ledger.jsonl.hist*/x")
		self.check("free", self.root / "work" / "other.jsonl", agent="id1")

	def test_lists_under_other_names(self):
		"""The home's lists by `tooling.tasks_file` and `tooling.questions_file` are protected under whatever name and place they have."""
		self.use(tooling={"tasks_file": "plan/T.md", "questions_file": "plan/Q.md"})
		self.check("protected", "plan/T.md", "plan/Q.md", "echo a > plan/T.md", agent="id2", cwd="local")

	def test_every_project_of_a_wildcard(self):
		"""A write that reaches several projects is checked against each of them, not only the first."""
		self.use(one={"protected_files": ["docs/secret.md"]})
		self.master = "another session"
		self.check("protected", "rm ../*/docs/secret.md", "rm ../*/docs/open-tasks.md")

	def test_own_work_folder_setting(self):
		"""With `tooling.agent_cache_dir` the work folder of a job lies there and not below the state folder."""
		self.use(state="local/.state", tooling={"agent_cache_dir": "cache"}, write_folders=["src"])
		local = self.root / "local"
		self.assertEqual(Path(workdirs.agents_folder()), local / "cache")
		self.check("free", local / "cache" / "t1-start" / "x", agent="id1")
		self.check("foreign", local / ".state" / "agents" / "t9-other" / "x", agent="id1")

	def test_folder_under_another_name(self):
		"""A path that only the disk shows to be in a project (a second mount point) counts as that project."""
		self.patch(type(home.PROJECTS), "on_disk", lambda registry, path: "two" if "/mount/" in str(path) else None)
		self.check("foreign", self.root / "mount" / "x.py", "rm ../mount/x.py", agent="id1")

	def test_the_master_writes_them(self):
		"""The session that holds the master lock is not stopped."""
		self.check("free", "docs/tasks/open-tasks.md", "docs/tasks/history/history-0001.jsonl", self.root / "two" / "src" / "x.py", "rm -rf ../local/docs/history", "echo a > ../two/docs/open-tasks.md")

	def test_history_setting(self):
		"""Without copies of the history the folder is an ordinary one; a list stays protected."""
		self.use(history=False)
		self.check("free", "docs/tasks/history/history-0001.jsonl", "rm -rf docs/tasks/history", agent="id1")
		self.check("protected", "docs/tasks/open-tasks.md", "docs/open-tasks.md", agent="id1")
		self.use(one={"folders": {"tasks": "work/lists"}}, folders={"tasks": "plan"})
		self.check("protected", "work/lists/open-tasks.md", "work/lists/history/history-0007.jsonl", "touch work/lists/history", agent="id1")
		self.check("free", "docs/tasks/open-tasks.md", "docs/tasks/history/history-0001.jsonl", "work/lists/x.md", agent="id1")
		self.check("protected", "plan/open-tasks.md", "plan/history/history-0001.jsonl", agent="id2", cwd="local")

	# ---- the work folder and .smk ----
	def test_work_copy(self):
		"""The work folder of the job is its own, also when the state lies in the home: a copy in it is no project. Every other folder there stays refused."""
		self.use(state="local/.state", write_folders=["src"])
		agents = self.root / "local" / ".state" / "agents"
		for name in ("t1-start/copy/docs", "other/copy", "t4-new"):
			(agents / name).mkdir(parents=True)
		self.check("free", agents / "t1-start" / "copy" / "src" / "x.py", agents / "t1-start" / "copy" / "docs" / "open-tasks.md", "echo a > %s/t1-start/report.md" % agents, "rm -rf %s/t1-start/copy" % agents,
		           "cd %s/t1-start/copy && touch new && rm -rf ./*" % agents, "cp -r . %s/t1-start/copy2" % agents, agent="id1")
		self.check("free", agents / "t2-moved" / "x", "echo a > %s/t2-moved/x" % agents, agent="id2", cwd="local")
		self.check("foreign", agents / "other" / "copy" / "x.py", agents / "x", agents / "t1-start", "rm -rf %s" % agents, "rm -rf %s/*" % agents, "touch %s/t1-start/../other/x" % agents, self.root / "local" / ".state" / "x", agents / "t1-start2" / "x", agent="id1")
		(agents / "t1-start" / "out").symlink_to(self.root / "two")
		(agents / "t1-start" / "file").symlink_to(self.root / "two" / "src" / "x.py")
		self.check("foreign", agents / "t1-start" / "out" / "x", "touch %s/t1-start/out/x" % agents, agents / "t1-start" / "file", "echo a > %s/t1-start/file" % agents, agent="id1")
		with mock.patch.dict(os.environ, SMK_AGENT_JOB="new-job"):
			self.use(state="local/.state", selected="one")
			self.check("free", agents / "new-job" / "x")
			self.check("foreign", agents / "t1-start" / "x")

	def test_link_in_place_of_the_work_folder(self):
		"""A work folder that is a link to a project is no work folder."""
		self.use(state="local/.state")
		agents = self.root / "local" / ".state" / "agents"
		agents.mkdir()
		(agents / "t1-start").symlink_to(self.root / "two")
		self.check("foreign", agents / "t1-start" / "src" / "x.py", self.root / "two" / "src" / "x.py", agent="id1")

	def test_name_of_the_work_folder(self):
		"""Only the plain name of a job names a work folder."""
		agents = Path(workdirs.agents_folder())
		self.assertEqual(agents, self.root / "local" / ".smk" / "agents")
		for job, path, own in (("t1", "t1/x", True), ("t1", "t1", False), ("t1", "t2/x", False), ("", "x", False), (None, "t1/x", False), (".", "x", False), ("..", "../x", False), ("t1/a", "t1/a/x", False)):
			for base in (agents, self.root / "state" / "copies"):	# `copy JOB` puts the working copy into the second one
				self.assertEqual(workdirs.in_own_work(str(base / path), job), own, (job, base, path))
			self.assertFalse(workdirs.in_own_work(str(self.root / "state" / "other" / path), job))

	def test_temporary_folder(self):
		"""An agent writes into .smk/ of its own project only, whatever `write_folders` says, and never into the databases there."""
		self.check("free", "ls .smk/tmp/t1", "mkdir -p .smk", agent="id1")
		self.assertFalse((self.root / "one" / ".smk").exists())
		self.check("free", ".smk/tmp/t1/x", agent="id1")
		self.assertEqual((self.root / "one" / ".smk" / ".gitignore").read_text(), "*\n", "git does not see the first file either")
		for projects in (True, False):
			for setting in ([], ["src"]):
				self.use(one={"write_folders": setting}, projects=projects, write_folders=setting)
				cwd, agent = ("one", "id1") if projects else ("local", "id2")
				self.check("free", ".smk/tmp/t1/x", ".smk/x", "mkdir -p .smk/tmp/t1 && echo a > .smk/tmp/t1/x", "rm -rf .smk/tmp/t1", agent=agent, cwd=cwd)
				for target in (".smk/db/x.sqlite", ".smk/db", "echo a > .smk/tmp/../db/x"):
					self.assertIn("only the kit writes there", self.answer(*(("Bash", {"command": target}) if " " in target else ("Write", {"file_path": target})), agent=agent, cwd=cwd), target)
				self.assertIn("is outside its docs", self.answer("Write", {"file_path": "src2/.smk/x"}, agent, cwd))
				self.assertIn(".smk/tmp/<job>/", self.answer("Write", {"file_path": "src2/x"}, agent, cwd))
		self.use()
		self.check("foreign", self.root / "two" / ".smk" / "tmp" / "x", self.root / "local" / ".smk" / "tmp" / "x", "mkdir -p ../two/.smk/tmp", agent="id1")
		self.assertFalse((self.root / "two" / ".smk").exists())
		self.file("one", ".smk/db/ledger.sqlite")
		self.file("local", ".smk/db/ledger.sqlite")
		for projects in (True, False):
			self.use(projects=projects)
			cwd, agent = ("one", "id1") if projects else ("local", "id2")
			for command in ("rm -rf .smk", "mv .smk ../work/s", "rm -rf .smk/*", "rm -rf .smk/{tmp,db}", "rm -rf .smk/d?", "find .smk -delete", "find .smk -type f -exec rm {} +", "rm -rf .smk/tmp/../db", "cd .smk && rm -rf db", "rm -rf ../%s/.smk" % cwd, "rm .smk/$X/ledger.sqlite"):
				self.assertIn("only the kit writes there", self.answer("Bash", {"command": command}, agent, cwd), command)
			self.check("free", "rm -rf .smk/tmp", "rm -rf .smk/tmp/*", "find .smk/tmp -delete", "mv .smk/tmp/a src/", "cp .smk/db/ledger.sqlite ../work/", "rm -rf ./*.log", agent=agent, cwd=cwd)
			self.check("free", "rm -rf .smk/x", cwd=cwd)
		self.use()
		shutil.rmtree(self.root / "one" / ".smk")
		(self.root / "one" / ".smk").symlink_to(self.root / "two")
		self.check("foreign", self.root / "one" / ".smk" / "x", agent="id1")

	# ---- one project ----
	def test_home_without_added_projects(self):
		"""No other project, no new rule: the lists by their setting, everything else as it was."""
		self.use(projects=False)
		self.master = "another session"
		self.check("free", "docs/tasks/open-tasks.md", "docs/history/history-0001.jsonl", STATUS + "other.md", "rm -rf docs", "mv docs/open-tasks.md a", "rm " + str(self.root / "two" / "src" / "x.py"), agent="id1", cwd="local")
		self.check("protected", "docs/open-tasks.md", "echo a > docs/open-tasks.md", agent="id1", cwd="local")


if __name__ == "__main__":
	unittest.main()
