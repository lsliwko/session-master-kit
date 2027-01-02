"""The hook and the `git` setting: an agent may read, search, diff and compile the modules that write it, and cannot change a `git` field
of the settings file. No git runs."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)


class Hook(unittest.TestCase):
	"""A home with a copy of the kit."""

	@classmethod
	def setUpClass(cls):
		"""Load the copy in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		(kit / "session-master-config.json").write_text(json.dumps({}), encoding="utf-8")
		env = mock.patch.dict(os.environ, dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off"), clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("setting_hook_master", kit / "master.py")

	def reason(self, command, **extra):
		"""The hook's decision for a shell command."""
		return self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(self.home), **extra))

	def test_agents_read_the_modules(self):
		"""Printing lines, the kit's search, diff and a compile check of a named module are no use of it; other forms of these programs are."""
		for name in ("session/git_commit.py", "dashboard/projects_panel.py"):
			path = "session-master-kit/smk/" + name
			for command in ("sed -n 1,20p " + path, "sed -n '5p' " + path, "sed -n '5,$p' %s | head" % path, "diff -u a/%s b/%s" % (path, path),
			                "python3 -I session-master-kit/code-search.py outline " + path, "python3 session-master-kit/doc-search.py q " + path,
			                "python3 -I -m py_compile " + path, "python -B -I -m py_compile " + path):
				self.assertFalse(self.reason(command, agent_id="a1"), command)
			for command in ("sed -i 1d " + path, "sed -n 1e " + path, "sed -n 1p -i " + path, "sed -n 1p " + path + " | sh", "python3 " + path,
			                "python3 -m runpy " + path, "python3 /tmp/x.py " + path, "perl -n -e x " + path,
			                "PYTHONPATH=. python3 -m py_compile " + path, "diff a %s; python3 %s" % (path, path),
			                # without -I a module of the folder is run; a file outside the installed kit is not the kit's own
			                "PYTHONPATH=. python3 -I -m py_compile " + path, "python3 -m py_compile " + path, "python -B -m py_compile " + path,
			                "python3 -I -m py_compile /tmp/x/" + path, "cd /tmp && python3 -I -m py_compile " + path,
			                "python3 -I -m py_compile %s /tmp/x.py" % path):
				self.assertTrue(self.reason(command, agent_id="a1"), command)

	def test_agents_edit_the_settings_file(self):
		"""An agent cannot change a git field of the settings file; other changes of it and the master stay as before."""
		path = self.home / "session-master-kit" / "session-master-config.json"
		text = '// s\n{"git": "read-only", "a": 1, "b": 1, "projects": {"x": {"git": "deny"}, "y": {}}}'
		self.addCleanup(path.write_bytes, path.read_bytes())
		path.write_text(text, encoding="utf-8")
		refused = ("BLOCKED (agent): only the user can change the git setting, in the dashboard. A sub-agent may only read a settings file of the "
		           "kit from the shell, and edit it where the result can be checked: report your wish to the master.")

		def call(tool, agent=True, **inp):
			"""Return the hook's block reason for a tool call."""
			inp.setdefault("file_path", str(path))
			return self.m._hook_builtin_reason(dict(tool_name=tool, tool_input=inp, cwd=str(self.home), **({"agent_id": "a1"} if agent else {})))

		on = dict(old_string='"read-only"', new_string='"commit"')
		for tool, inp in (("Edit", on), ("Edit", dict(old_string='"deny"', new_string='"commit"')),
		                  ("Edit", dict(old_string='"y": {}', new_string='"y": {"git": "commit"}')),
		                  ("Edit", dict(old_string='"y": {}', new_string='"y": {"repos": [{"path": "/tmp/r", "git": "commit"}]}')),
		                  ("Edit", dict(old_string="1", new_string='1, "git": "commit"', replace_all=True)),
		                  ("MultiEdit", dict(edits=[dict(old_string='"a": 1', new_string='"a": 2'), on])),
		                  ("Write", dict(content=text.replace("read-only", "commit"))), ("Write", dict(content="{ broken"))):
			self.assertEqual(call(tool, **inp), refused, (tool, inp))
			self.assertNotEqual(call(tool, False, **inp), refused)
		for tool, inp in (("Edit", dict(old_string="1", new_string="2")), ("Edit", dict(old_string="1", new_string="2", replace_all=True)),
		                  ("Write", dict(content="\ufeff" + text.replace('"a": 1', '"a": 3'))),
		                  ("Write", dict(file_path=str(self.home / "docs" / "other.json"), content='{"git": "commit"}'))):
			self.assertNotEqual(call(tool, **inp), refused, (tool, inp))
		patch = "*** Begin Patch\n*** Update File: session-master-kit/session-master-config.json\n*** End Patch"
		self.assertEqual(self.m._hook_builtin_reason(dict(tool_name="apply_patch", tool_input={"command": patch}, cwd=str(self.home), agent_id="a1")), refused)
		for command in ("sed -i s/read-only/commit/ session-master-kit/session-master-config.json", "cp x.json session-master-kit/session-master-config.json",
		                "echo '{}' > session-master-kit/session-master-config.json"):
			self.assertEqual(self.reason(command, agent_id="a1"), refused, command)
			self.assertNotEqual(self.reason(command), refused)
		self.assertNotEqual(self.reason("cat session-master-kit/session-master-config.json > x.json", agent_id="a1"), refused)


	def test_stars_of_a_run_python_script(self):
		"""A Python script which the line runs may hold operators, comments, regular expressions and patch markers; a star which may
		be a file pattern, and a text which is no Python, count as before."""
		def line(body, run="python3 -I docs/probe.py", file="docs/probe.py"):
			return "cat > %s <<'PY'\nplace = 'session-master-kit'\n%s\nPY\n%s" % (file, body, run)

		for body in ("size = 2 ** 10", "total = place.count('s') * 3", "def f(*a, **kw):\n\treturn a", "n = 1  # as in *.json",
		             "import re\nre.search(r'a\\s*b', 'ab')", "patch = '*** Begin Patch\\n*** End Patch\\n'",
		             "edit('x.py', 'def f(a, b):', 'def f(a, *, b=False):')", "new = 'def f(a, *, b, c):'", "new = 'self.run([\"wait\"] * 9)'"):
			self.assertIsNone(self.reason(line(body), agent_id="a1"), body)
		for command in (line("import glob\nfor f in glob.glob('*', root_dir=place):\n\topen(f, 'w')"),
		                line("import os\nos.system('cd %s; rm * 9' % place)"), line("import os\nos.system('cd %s; rm a, * b=1' % place)"),
		                line("import os\nos.system('cd %s; rm {a,*,b=1}' % place)"), line("import os\nos.system('cd %s; rm [a] * 9' % place)"),
		                line("open(place + '/session-master-config.json', 'w')"),
		                line("cp x.json session-master-kit/*", run="bash docs/probe.sh", file="docs/probe.sh")):
			self.assertTrue(self.reason(command, agent_id="a1"), command)

	def test_literal_setting_name_in_output(self):
		"""Data in a literal write is harmless. A settings destination or an executable tail is still checked."""
		name = "session-master-kit/session-master-config.json"
		refused = ("BLOCKED (agent): only the user can change the git setting, in the dashboard. A sub-agent may only read a settings file of the "
		           "kit from the shell, and edit it where the result can be checked: report your wish to the master.")
		for op in (">", ">>"):
			for template in ("cat %s %%s <<'END'\n%s\nEND" % (op, name), "echo '%s' %s %%s" % (name, op), "printf '%s' %s %%s" % (name, op)):
				self.assertIsNone(self.reason(template % "docs/notes.md", agent_id="a1"))
				self.assertEqual(self.reason(template % name, agent_id="a1"), refused)
				self.assertEqual(self.reason(template % "docs/notes.md" + "\necho x > " + name, agent_id="a1"), refused)

	def test_loop_over_words_which_only_reads(self):
		"""A loop over plain words whose body only reads is a read; one which writes, or may change its variable, is not."""
		names = "session-master-kit/session-master-config.json AGENTS.md"
		for command in ('for f in %s; do wc -l "$f"; done' % names, 'for f in %s; do grep -n git "${f}" | head -3; done' % names,
		                "for f in %s\ndo\n\tcat $f\ndone" % names):
			self.assertIsNone(self.reason(command, agent_id="a1"), command)
		for command in ('for f in %s; do sed -i 1d "$f"; done' % names, 'for f in %s; do cp x.json "$f"; done' % names,
		                'for f in %s; do cat x.json > "$f"; done' % names, 'for f in %s; do read f < x; sort -o "$f" x; done' % names,
		                'for f in %s; do python3 x.py "$f"; done' % names, 'for f in %s; do cat "$f"; done; rm "$f"' % names):
			self.assertTrue(self.reason(command, agent_id="a1"), command)

	def settings(self, text=b'{"git": "read-only", "a": 1}'):
		"""The settings file of the home with TEXT, restored afterwards; returns (path, decision for an agent's call of a tool)."""
		path = self.home / "session-master-kit" / "session-master-config.json"
		self.addCleanup(path.write_bytes, path.read_bytes())
		path.write_bytes(text)

		def call(tool, **inp):
			"""Return the hook's block reason for an agent's tool call."""
			inp.setdefault("file_path", str(path))
			return self.m._hook_builtin_reason(dict(tool_name=tool, tool_input=inp, cwd=str(self.home), agent_id="a1"))
		return path, call

	def test_edit_that_cannot_be_computed(self):
		"""Another host's keys, a text that is not there, a missing content or another tool: refused, though nothing shows a change."""
		_, call = self.settings()
		for tool, inp in (("Edit", dict(old_str='"read-only"', new_str='"commit"')), ("Edit", dict(diff="x")),
		                  ("Edit", dict(oldString='"read-only"', newString='"commit"')), ("Edit", dict(old_string="absent", new_string="x")),
		                  ("Edit", dict(old_string="1")), ("Edit", dict(old_string="", new_string="x")), ("Write", dict()), ("NotebookEdit", dict())):
			self.assertIn("report your wish", str(call(tool, **inp)), (tool, inp))

	def test_edit_with_other_line_ends(self):
		"""A CRLF file and an LF text, and the reverse, are compared alike."""
		_, call = self.settings(b'{\r\n"git": "read-only",\r\n"a": 1\r\n}')
		self.assertIn("git setting", str(call("Edit", old_string='"read-only",\n"a": 1', new_string='"commit",\n"a": 1')))
		self.assertIsNone(call("Edit", old_string='"read-only",\r\n"a": 1', new_string='"read-only",\r\n"a": 2'))

	def test_every_occurrence(self):
		"""With replace_all a later occurrence counts, also when the first one is in a comment."""
		_, call = self.settings(b'// read-only\n{"git": "read-only"}')
		self.assertIn("git setting", str(call("Edit", old_string="read-only", new_string="commit", replace_all=True)))
		self.assertIsNone(call("Edit", old_string="read-only", new_string="commit"))

	def test_shell_commands_that_name_the_file(self):
		"""By path, pattern, find or inline code: only plain reads pass; a copy of the kit elsewhere is not the settings file."""
		self.settings()
		f, d = "session-master-kit/session-master-config.json", "session-master-kit"
		name = "session-master-config.json"
		for command in ("sed -i s/a/b/ %s/*.json" % d, "sed -i s/a/b/ %s/session-master-con*" % d, "cd %s && sed -i s/a/b/ *.json" % d,
		                "python3 - <<'E'\np='%s'\nopen(p,'w').write('')\nE" % f,
		                "python3 - <<'E'\nfrom pathlib import Path\np=Path('%s'); p.write_text('')\nE" % f,
		                "python3 -c \"import json; p='%s'; d=json.load(open(p)); json.dump(d, open(p,'w'))\"" % f,
		                "python3 -c \"open(__import__('pathlib').Path('%s')/'%s','w')\"" % (d, name),
		                "find %s -name '*config.json' -exec sed -i s/a/b/ {} +" % d, "find . -name '*config.json' -delete",
		                "python3 -m json.tool " + f,	# without -I a module of the folder is run
		                "cat $(echo %s)" % f, "X=1 cat " + f, "rg --pre sh x " + f, "python3 -m json.tool x.json " + f,
		                "python3 -m json.tool %s out" % f, "python3 x.py " + f, "perl -m json.tool " + f, "cat %s; rm %s" % (f, f),
		                "sed -i s/a/b/ $PWD/" + f, "cat a > " + f):
			self.assertIn("git setting", str(self.reason(command, agent_id="a1")), command)
		for command in ("sed -n 1p " + f, "cat " + f, "head -3 %s | tail -1" % f, "grep git %s 2>/dev/null" % f, "jq .git " + f, "wc -l %s; ls %s" % (f, f), "cat %s; rm x" % f,
		                "stat " + f, "diff %s /tmp/x" % f, "python3 -I -m json.tool " + f, "python3 -B -I -m json.tool %s" % f,
		                "cd %s && cat %s" % (d, name), "python3 -I session-master-kit/code-search.py q " + name,
		                "sed -i s/a/b/ /nowhere/copy/session-master-kit/%s" % name, "cd /nowhere && sed -i s/a/b/ " + name,
		                "find /nowhere -name '*.json' -delete", "rm *.txt"):
			self.assertNotIn("git setting", str(self.reason(command, agent_id="a1")), command)

	def test_reads_as_agents_are_told_to_run_them(self):
		"""A compile check behind nice and sed with addresses are reads; -i and -e forms, and other programs, are not."""
		path = "session-master-kit/smk/dashboard/projects_panel.py"
		for command in ("nice -n 20 python3 -I -m py_compile " + path, "sed -n '/def panel/,+20p' " + path, "sed -n '/a/,/b/p' " + path,
		                "sed -n '/a\\/b/p' " + path):
			self.assertIsNone(self.reason(command, agent_id="a1"), command)
		for command in ("sed -i 1p " + path, "sed -e 1p " + path, "sed -n '/a/e id' " + path, "nice -n 20 python3 " + path,
		                "nice -n 20 python3 -m py_compile " + path,
		                "bash -m py_compile " + path, "ruby session-master-kit/code-search.py " + path):
			self.assertIsNotNone(self.reason(command, agent_id="a1"), command)

	def test_what_names_the_file_and_what_reads_it(self):
		"""A lone `*` and a pattern elsewhere name nothing unless the folder of the file is named, plain reads pass, and changes stay refused."""
		self.settings()
		d, name = "session-master-kit", "session-master-config.json"
		f = d + "/" + name
		allowed = ('python3 -c "print(2 * 3)"', "python3 -c 'a=[0] ; b = a * 3'", 'python3 -c "x = 6 * 7; print(x)"',
		           "echo '- * item' >> docs/notes.md", "printf '%s\\n' '**Done** * ok'", "python3 tests/run.py --only '*'",
		           "python3 x.py --glob '*.json'", "tar czf /tmp/a.tgz *", 'git commit -m "note * x"', "echo 'a * b' | grep a",
		           "sed -n 1,5p " + f, "nice -n 20 cat " + f, "nice -n 20 sed -n 1p " + f, "git diff " + f, "git -C . --no-pager log -p " + f,
		           "git blame " + f, "find . -name '*.json'", "find . -type f -name '*' | wc -l",
		           # M7, M12, M13
		           "sed -i 1d " + d, "find . -type f -newer x | xargs wc -l", 'python3 %s/master.py t-add "x %s"' % (d, name),
		           # ordinary commands that do not name the folder of the file
		           'python3 -I -c "print(2 * 3)"', 'nice -n 20 python3 -c "print(2 * 3)"', 'python3 -c "import json; print(2 * 3)"',
		           "awk '{print $1 * 2}' docs/a.md", "echo $((i * 2))", 'echo "$HOME * x"', "python3 x.py --only '*' > /tmp/l", "LOG=a x.py '*'",
		           "python3 x.py --glob '*.json' < docs/a.md", "cd . && x.py '*.json'", "x.py 'SELECT * FROM t'", "echo '6 * 7' | bc -l",
		           "node -e 'console.log(2 * 3)'", "python3 - <<'E'\nprint(2 * 3)\nE",
		           # another path below the folder, a bare name outside the root, stars alone in an unknown folder
		           "pushd /nowhere && sed -i 1d " + name, *("find /nowhere %s %s -delete" % (o, name) for o in ("-name", "-iname")),
		           "x.py %s/master.py --glob '*.json'" % d, "cd /nowhere/%s && sed -i 1d %s" % (d, name), 'cd "$X" && x.py \'*\' \'**\'')
		refused = ("sed -i s/a/b/ %s/*.json" % d, "cd %s && sed -i s/a/b/ *.json" % d, "sed -i s/a/b/ %s/{session-master-config,x}.json" % d,
		           "find %s -name '*config.json' -exec sed -i s/a/b/ {} +" % d, "find . -name '*.json' -delete",
		           "find . -name '*.json' -execdir rm {} +", "find . -name '*.json' -fprint x", "git checkout -- " + f,
		           "git diff --output=%s a b" % f, "git log --output %s" % f, "git grep -Ovi x " + f, "git diff --ext-diff " + f,
		           "git -c core.pager=x log " + f, "nice -n 20 sed -i 1d " + f, "sed -n 1,5p %s > %s" % (f, f),
		           # M10, M11
		           'cd "$X" && sed -i 1d ' + name, "cd %s && sed -i 1d ./%s" % (d, name),
		           # a star in a text that a shell runs or a variable holds
		           "bash -c 'cd %s && sed -i 1d *'" % d, "sh -c 'cd %s && sed -i 1d *'" % d, "cd %s && bash -c 'sed -i 1d *'" % d,
		           'cd %s && env bash -c "sed -i 1d *"' % d, "eval 'cd %s && sed -i 1d *'" % d, "echo 'cd %s && sed -i 1d *' | sh" % d,
		           "cd %s && F='*' && sed -i 1d $F" % d, "cd %s && F='*'; sed -i 1d $F" % d, "bash -c 'sed -i 1d %s/*.json'" % d,
		           "bash -c 'sed -i 1d %s/*-config.json'" % d, "bash <<'E'\ncd %s\nsed -i 1d *\nE" % d,
		           # a folder that cannot be known
		           'D=$(echo %s); cd "$D" && sed -i 1d *.json' % d, "D=$(echo %s); cd $D; sed -i 1d *config.json" % d,
		           'read D <<< %s; cd "$D" && sed -i 1d *.json' % d, 'ls -d %s | while read d; do cd "$d" && sed -i 1d *.json; done' % d,
		           'cd "$(git rev-parse --show-toplevel || pwd)/%s" && sed -i 1d *.json' % d,
		           # a pattern that inline code resolves elsewhere, also behind the name of a text function
		           "python3 -c \"import os,glob; os.chdir('%s'); [open(p,'w') for p in glob.glob('*.json')]\"" % d,
		           "python3 -c \"__import__('os').chdir('%s');open(__import__('glob').glob('*.json')[0],'w')\"" % d,
		           "python3 - <<'E'\nimport os,glob\nos.chdir('%s')\nglob.glob('*.json')\nE" % d,
		           "python3 -c \"import os,sys; os.chdir('%s')\" '*.json'" % d,
		           "sed -i 1d ses\\sion-master-kit/session-master-config.json",
		           # actions and options that write or run
		           *("find . -name '*.json' %s x" % a for a in ("-ok", "-okdir", "-fprint0", "-fprintf", "-fls")),
		           "git grep --open-files-in-pager=x read-only -- " + f, "git diff --textconv " + f, "git grep -nOvi x -- " + f,
		           # the folder is named, the pattern is meant for it
		           *("tar -xf a.tar %s '%s'" % (o, q) for o, q in (("-C " + d, "*config.json"), ("--directory=%s/" % d, "*.json"), ("--cd " + d, "*.json"))),
		           "{cd,%s} && sed -i 1d *.json" % d, "{pushd,%s} && sed -i 1d *.json" % d,
		           # an unknown folder, a path from a folder of the command
		           'cd "$X" && sed -i 1d *.json', "cd docs && x.py ../" + f, "(sed -i 1d %s/*.json)" % d,
		           # a name in quotes, behind another option, or in a line that cannot be read
		           'x.py %s/session-master-"config".json' % d, "x.py --name " + name, "x.py 'a " + name, "F=" + name)
		for command in allowed:
			self.assertNotIn("git setting", str(self.reason(command, agent_id="a1")), command)
		for command in refused:
			self.assertIn("git setting", str(self.reason(command, agent_id="a1")), command)

	def test_words_with_variables_and_the_home_sign(self):
		"""A path written with a variable or with `~` names the file."""
		self.settings()
		tail = "session-master-kit/session-master-config.json"
		with mock.patch.dict(os.environ, KITDIR=str(self.home / "session-master-kit"), HOME=str(self.home.parent)):
			for command in ('python3 /tmp/x.py "$KITDIR/session-master-config.json"', "python3 /tmp/x.py ~/%s/%s" % (self.home.name, tail)):
				self.assertIn("git setting", str(self.reason(command, agent_id="a1")), command)

	def test_edits_that_change_or_keep_the_setting(self):
		"""Which edit tool calls are refused, by the settings text they start from."""
		git, none, lines = b'{"git": "read-only", "a": 1}', b'{"a": 1}', b'{"git": "read-only",\n"a": 1}'
		for text, tool, inp, refused in (
				(none, "Write", {}, True),
				(b"{ broken", "Write", {}, True),
				(git, "NotebookEdit", dict(old_string="1", new_string="2"), True),
				(git, "MultiEdit", dict(edits=[dict(old_string='"a": 1', new_string='"a": 2')]), False),
				(git, "Edit", dict(old_string="", new_string=" "), True),
				(lines, "Edit", dict(old_string='"read-only",\r\n"a": 1', new_string='"commit",\n"a": 1'), True)):
			_, call = self.settings(text)
			self.assertEqual("git setting" in str(call(tool, **inp)), refused, (text, tool, inp))


if __name__ == "__main__":
	unittest.main()
