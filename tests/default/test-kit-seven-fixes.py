"""The guard lets a plain read of a master-only script through and nothing else, its git-setting refusal names the cause, blocked tasks
call for no review, the reminder for an unowned task slows down, and one t-list computes the token summary once. Nothing is run."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[2]


class Guard(unittest.TestCase):
	"""A home with a copy of the kit, one added project and a master-only script of each."""

	@classmethod
	def setUpClass(cls):
		"""Load the copy in a temporary home."""
		project = tkit.temp_project()
		cls.home = Path(project.proj).resolve()
		other = tempfile.TemporaryDirectory()
		cls.addClassCleanup(other.cleanup)
		kit = Path(tkit.copy_kit(cls.home / "session-master-kit"))
		cls.settings = kit / "session-master-config.json"
		cls.settings.write_text(json.dumps({"master_only_commands": ["build-all\\.sh"], "projects": {
			"extra": {"folder": str(Path(other.name).resolve()), "master_only_commands": ["special-build"]}}}), encoding="utf-8")
		env = mock.patch.dict(os.environ, dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off"), clear=True)
		env.start()
		cls.addClassCleanup(env.stop)
		cls.m = tkit.load_path("seven_fixes_master", kit / "master.py")
		cls.other = Path(other.name).resolve()

	def reason(self, command, cwd=None):
		"""The hook's decision for a sub-agent's shell command while another session is the master."""
		lock = sys.modules[self.m.master_blocks.__module__]
		with mock.patch.object(lock, "master_blocks", return_value="lead"):
			return self.m._hook_builtin_reason(dict(tool_name="Bash", tool_input={"command": command}, cwd=str(cwd or self.home), agent_id="a1"))

	def scripts(self):
		"""(folder, script) of the home's own pattern and of the project's."""
		return ((self.home, "tools/build-all.sh"), (self.other, "tools/special-build.sh"))

	def test_plain_reads_pass(self):
		"""Reading a master-only script is not running it."""
		for folder, f in self.scripts():
			for command in ("head -40 F", "grep -n x F", "tail -n 5 F 2>&1", "cut -c1-9 F", "cat F 2>/dev/null | cut -c1-200 | head",
			                "wc -l F && ls -l F; stat F", "grep -E 'a{2}|$x (y)*' F"):
				self.assertFalse(self.reason(command.replace("F", f), folder), command + " " + f)

	def test_running_stays_refused(self):
		"""Every form that runs the script, or may, is refused."""
		forms = ("F", "./F", "bash F", "sh F", "head x; F", "head x && F", "head x || F", "head x | F", "head x\nF", "echo $(F)",
		         'grep "$(F)" x', "echo `F`", "cat <(F)", "echo x | xargs F", "find . -exec F {} ;", "env F", "head F > copy; sh copy",
		         'head F > "$D/copy"', "cat F | sh", "bash <<E\nF\nE", "rg --hostname-bin=F x", "A=1 head F", "head F & F",
		         "python3 -I session-master-kit/master.py proc-wait F")
		for folder, f in self.scripts():
			for command in forms:
				self.assertIn("BLOCKED", self.reason(command.replace("F", f), folder) or "", command + " " + f)

	def test_only_the_short_list_reads_a_script(self):
		"""Nothing else that names a master-only script passes: other programs, expansions, redirects and line breaks."""
		cont = "\\\n"
		forms = (
			"find . -maxdepth 0 {-exec,bash,F} \\;", "rg {--pre,bash} . F", "git grep {-Obash,.} -- F", "git diff {--output=copy,HEAD} -- F",
			"nice -n {5,bash,F} cat x", "python3 -m json.tool {F,copy}", "sed -n 1p {-e,'1e bash F'} x", 'cat "$' + cont + '(bash F)"',
			"cat <<E\n$" + cont + "(bash F)\nE", "cat <<E\nE" + cont + "\nbash F\nE", "ls -d -- --pre=bash; rg $_ . F",
			"find .${IFS}-maxdepth${IFS}0${IFS}-exec${IFS}bash${IFS}F${IFS}';'", "git grep -3Obash . -- F",
			"git grep --untracked -3O . -- F", "python3 /tmp/x/session-master-kit/code-search.py F", "python3 -m py_compile F",
			"cat F >&1.copy", "cat F >&1.d/copy", "cd tools && cat ../F >&1.copy", "cat F >&2x", "find . -maxdepth 0 -exe? bash F \\;",
			"rg x * F", "git diff F", "diff F F", "sed -n 1p F", "/bin/cat F", "egrep x F", "'bash' F", "cat F > copy", "cat F 2>/dev/nullx",
			"cat F 2>/dev/null.d/x", "cat F\n", "cat F |& head", "cat F ;; head", "cat ~/F", 'cat "$HOME/F"', "cat F*", "cat F?",
			"cat [F]", "cat \\F", "cat {F,x}", "cat (F)", "cat F &", "cat F && F", "cat F; ./F", "stat F | bash", "A=1 cat F")
		for folder, f in self.scripts():
			for command in forms:
				self.assertIn("BLOCKED", self.reason(command.replace("F", f), folder) or "", command + " " + f)

	def test_a_command_of_the_kit_named_as_a_pattern_is_refused(self):
		"""A project may keep a command of the kit to the master; no python command passes as a read of it."""
		original = self.settings.read_text(encoding="utf-8")
		self.addCleanup(self.settings.write_text, original, "utf-8")
		data = json.loads(original)
		data["master_only_commands"].append("doc-search\\.py index")
		self.settings.write_text(json.dumps(data), encoding="utf-8")
		kit = sys.modules[self.m._hook_builtin_reason.__module__]
		places = sys.modules[kit.__name__].write_places
		self.assertFalse(places.short_read("python3 -I session-master-kit/doc-search.py index"))

	def test_hidden_forms_do_not_change_settings(self):
		"""Joined lines, brace lists and options from variables or patterns are not plain reads."""
		c, cont = "session-master-kit/session-master-config.json", "\\\n"
		forms = (
			'grep git C "$' + cont + '(sed -i s/a/b/ C)"', "find . -name x {-delete}; cat C", "find C {-exec,sed,-i,s/a/b/,C} \\;",
			"grep git C; rg {--pre,bash} . x", "cat C <<E\n$" + cont + "(sed -i s/a/b/ C)\nE", "cat C <<E\nE" + cont + "\nrm C\nE",
			"cat C <<E\nx" + cont + "E\necho '\nE\nrm C\n: '", "cat C >&1.copy", "cat C; git grep -3Obash . -- C",
			"cat C; rg $_ .", 'cat C; rg "$_" .', 'cat C; git grep -"$x" y', "cat C; find .${IFS}-delete", "cat C; find . -delet?",
			"cat C; find *", "cat C; rg x [-]*", "cat C; sed -n 1p -?", "cat C; nice -n 5 cat $x", "cat C; git log ''*",
			"cat C; find . a{},-delete}", "cat C; rg x {1..3}")
		for command in forms:
			self.assertIn("BLOCKED", self.reason(command.replace("C", c)) or "", command)

	def test_hidden_forms_do_not_permit_the_master_commands(self):
		"""A joined line inside a printed text still runs what it holds."""
		for name in ("write-allow", "git-" + "commit"):
			command = 'echo "$\\\n(python3 session-master-kit/master.py %s x)"' % name
			self.assertIn("BLOCKED", self.reason(command) or "", command)

	def test_the_parser_refuses(self):
		"""Checked at the parser, since another rule of the hook may refuse the same command."""
		places = sys.modules[self.m._hook_builtin_reason.__module__].write_places
		for command in ("cat x >&1.copy", "cat x >&2x", "rg $_ . \\", "git grep -3Obash . -- x"):
			self.assertFalse(places.plain_reads(command), command)
		self.assertTrue(places.permits_itself('git grep -3Obash "python3 session-master-kit/master.py write-allow x"'))
		self.assertTrue(places.plain_reads("cat x >&2; cat x 2>&1|head"))

	def places(self):
		"""The guard module of the copied kit."""
		return sys.modules[self.m._hook_builtin_reason.__module__].write_places

	def test_each_sign_ends_a_short_read(self):
		"""One sign that the shell expands, redirects or runs, bare or in double quotes, and an unfinished line."""
		short = self.places().short_read
		for sign in "$`{}*?[]~()<>&\\\r\n":
			for command in ("cat x%sy", 'cat "x%sy"'):
				self.assertFalse(short(command % sign), repr(command % sign))
		for command in ("cat 'x\ny'", "cat 'x\ry'", "cat x;", "cat x |", "; cat x", "cat x ; ; cat y", "sort x", ""):
			self.assertFalse(short(command), repr(command))
		for command in ("cat x", "cat 'a$b' \"c d\" | head; wc x && ls"):
			self.assertTrue(short(command), command)

	def test_words_that_the_shell_may_turn_into_options(self):
		"""Forms of bash and zsh that are not one plain word."""
		reads = self.places().plain_reads
		forms = ("find . $=_", 'find . "$=_"', 'find . "x$=_"', 'find . "x$@"', "find . $~_", "find . $^_", "find . $+_", "find . ${x}",
		         "find . {\\\n-delete}", "find . {1.\\\n.3}", "git -C $x log", 'git -C "$@" log', 'git -C "$=x" log', 'git -C "$x$@" log',
		         "sed -n 1p $x", "rg x . --hostname-bin=sh", "python3 -I -m json.tool a.json${IFS}b.json", "python3 -I -m json.tool $_",
		         "python3 -I -m json.tool a*", "python3 -I -m json.tool a?", "python3 -I -m json.tool [a]")
		for command in forms:
			self.assertFalse(reads(command, str(self.home)), command)
		for command in ('git -C "$x" log', 'git -C "${x}/tools" log', "python3 -I -m json.tool a.json", "find . -name x"):
			self.assertTrue(reads(command, str(self.home)), command)

	def test_only_the_installed_kit_is_a_read(self):
		"""A file of the same name elsewhere is run, not read."""
		reads, home = self.places().plain_reads, str(self.home)
		kit = str(self.settings.parent)
		for name in ("code-search.py", "doc-search.py", "master.py"):
			self.assertTrue(reads("python3 -I session-master-kit/%s x" % name, home), name)
			self.assertTrue(reads("cd /tmp; python3 -I %s/%s x" % (kit, name)), name)
			for command in ("python3 /tmp/x/session-master-kit/%s x", "cd /tmp/x && python3 session-master-kit/%s x",
			                "pushd /tmp/x; python3 session-master-kit/%s x", "cd $x; python3 session-master-kit/%s x",
			                "cd -; python3 session-master-kit/%s x", "cd; python3 session-master-kit/%s x", "python3 '~/session-master-kit/%s' x"):
				self.assertFalse(reads(command % name, home), command % name)
			self.assertFalse(reads("python3 -I session-master-kit/%s x" % name), name)
		self.assertTrue(reads("python3 -I -m py_compile session-master-kit/master.py", home))
		for command in ("python3 -I -m py_compile x.py", "python3 -I -m py_compile session-master-kit/master.py /tmp/x.py"):
			self.assertFalse(reads(command, home), command)

	def test_printf_is_not_only_text_when_it_may_run_it(self):
		"""An option from a variable, and a number that zsh computes from its argument."""
		permits = self.places().permits_itself
		call = "python3 session-master-kit/master.py write-allow y"
		for command in ("ls -d -- -v; printf $_ 'a[$(%s)]' 1", "printf '%%d' 'path[$(%s)1]'", "printf '%%s %%*s' a 'path[$(%s)1]' b",
		                "printf -- '%%x\\n' 'path[$(%s)1]'"):
			self.assertTrue(permits(command % call), command % call)
		for command in ("printf '%%s\\n' '%s'", "printf 'items: %%s\\n' 2 '%s'"):
			self.assertFalse(permits(command % call), command % call)

	def table(self, rows, cwd=None):
		"""Each row is (passes as a plain read, command)."""
		reads = self.places().plain_reads
		for passes, command in rows:
			with self.subTest(command=command):
				self.assertEqual(reads(command, str(cwd or self.home)), passes)

	def link(self, target, name):
		"""A link NAME in the home for this test; skips where none can be made."""
		path = self.home / name
		try:
			os.symlink(target, path)
		except (OSError, NotImplementedError):
			self.skipTest("no links here")
		self.addCleanup(os.unlink, path)

	def test_a_kit_script_is_the_file_of_the_kit_itself(self):
		"""Python takes the modules of a script from the folder of the path as written."""
		(self.home / "lnk").mkdir()
		self.addCleanup((self.home / "lnk").rmdir)
		kit = self.settings.parent
		for name in ("master.py", "code-search.py", "doc-search.py"):
			self.link(kit / name, "lnk/" + name)
		self.link(kit, "kitlink")
		(self.home / "x.py").write_text("", encoding="utf-8")
		self.addCleanup((self.home / "x.py").unlink)
		self.link(self.home / "x.py", "session-master-kit/linked.py")	# a link inside the kit that leads out of it
		self.table([(False, "python3 -I -m py_compile session-master-kit/linked.py")])
		self.table([(False, c % n) for n in ("master.py", "code-search.py", "doc-search.py")
		            for c in ("python3 lnk/%s x", "python3 -I -m py_compile lnk/%s", "python3 kitlink/%s x", "cd kitlink && python3 -I -m py_compile %s")])
		self.table([(False, "python3 -I session-master-kit/sub/master.py x"), (False, "python3 -I session-master-kit/installer.py x"),
		            (False, "python3 -I session-master-kit/smk/master.py x"), (False, "python3 -I -m py_compile session-master-kit-x/a.py"),
		            (False, "python3 -I lnk/../session-master-kit/master.py x"), (False, "python3 -I session-master-kit/smk/../master.py x"),
		            (False, "python3 -I session-master-kit/$x/master.py x"), (False, "python3 -I -m py_compile session-master-kit/$x"),
		            (False, "python3 -I -m py_compile session-master-kit/*/x.py"),
		            (True, "python3 -I -m py_compile session-master-kit/smk/session/write_places.py"), (True, "python3 -I ./session-master-kit/master.py x")])
		self.table([(False, "python3 -I -m py_compile ~/x.py"), (False, "python3 -I -m py_compile =x.py"), (False, "python3 -I -m py_compile -"),
		            (True, "python3 -I -m py_compile master.py")], kit)

	def test_a_relative_script_needs_a_known_folder(self):
		"""Judged from no folder of this process."""
		with contextlib.chdir(self.home):
			self.assertFalse(self.places().plain_reads("python3 -I session-master-kit/code-search.py x"))

	def test_the_folder_of_a_command(self):
		"""Known only after `cd` or `pushd` with one literal operand."""
		for name in ("~", "$X", "*", "a?", "[a]", "-", "+1", "=x"):
			self.link(self.home, name)
		run = " && python3 -I session-master-kit/master.py t-list"
		unknown = ("cd ~", "pushd ~", "cd $X", "cd '$X'", "cd *", "cd a?", "cd [a]", "cd -", "cd +1", "cd =x", "cd", "cd ''", "cd . /tmp/evil",
		           "pushd . /tmp/evil", "cd -P .", "cd tools/..", "cd ..", "popd", "pushd .; popd")
		self.table([(False, c + run) for c in unknown] + [(True, c + run) for c in ("cd .", "pushd .", "cd . 2>/dev/null")])

	def test_modules_and_json_tool(self):
		"""Without -I a file of the folder is the module; a second file of json.tool is written."""
		self.table([(False, "python3 " + c) for c in (
			"-m json.tool a.json", "-B -m json.tool a.json", "-m py_compile session-master-kit/master.py", "-I -m json.tool - b.json",
			"-I -m json.tool -- -a.json b.json", "-I -m json.tool -- b.json", "-I -m json.tool -1 b.json", "-I -m json.tool a.json b.json",
			"-I -m json.tool -a.json", "-I -m json.tool --indent=2 -", "-I -m json.tool '--a b' c.json")])
		self.table([(True, "python3 " + c) for c in (
			"-I -m json.tool a.json", "-I -m json.tool", "-I -m json.tool -", "-B -I -m json.tool --sort-keys --indent=4 a.json", "-I -B -m py_compile session-master-kit/master.py")])

	def test_a_parameter_with_an_index_is_refused_everywhere(self):
		"""zsh computes the index, and runs what it holds."""
		cont = "\\\n"
		names = ("$argv[$_]", "$a[1]", "$#argv[$_]", "$+argv[$_]", "$=argv[$_]", "$~argv[$_]", "$^argv[$_]", "$@[$_]", "$*[$_]", "$1[$_]",
		         "$argv" + cont + "[$_]", "$@" + cont + "[$_]", "$" + cont + "argv[$_]", "$#" + cont + "argv[$_]")
		self.table([(False, c % n) for n in names for c in ('cat "%s"', "cat %s", "cat <<E\n%s\nE")])
		self.table([(False, 'git -C "$argv[@]" log'), (False, 'git -C "$x/[a]" log'), (True, 'cat "$a [1]" "${a}[1]"'), (True, "cat '$a[1]'"), (True, "cat <<'E'\n$a[1]\nE"),
		            (True, "cat <<E\n$a [1]\nE")])

	def test_a_variable_as_the_folder_of_git_only_before_the_subcommand(self):
		"""After it `-C` takes no value, so the variable is a free option."""
		self.table([(False, c) for c in ('git log -C "$_"', 'git diff -C "$_"', 'git -C . log -C "$_"', 'git -C -C log -C "$_"',
		                                 'git --no-pager show -C "$_"', 'git log -- -C "$_"')])
		self.table([(True, c) for c in ('git -C "$x" log', 'git --no-pager -C "$x" log', 'git -C . -C "$x" log')])

	def test_printf_formats(self):
		"""With `[` or `$` in an argument only a literal format of %s, %b, %q and %%."""
		permits = self.places().permits_itself
		call = "python3 session-master-kit/master.py write-" + "allow y"
		held = "'path[$(%s)]'" % call
		refused = ['printf "x$_" @', 'printf "$f" @', "printf $f @", r"printf '%ld\n' @", r"printf '%1$d\n' @", "printf '%5d' @", "printf '%5s' @",
		           "printf %d @", "printf -- %d @", "printf - %d @", "printf - -- %d @", r"printf '\045d' @",
		           r"printf '\x25d' @", "printf %s%d a @", "printf '$' @", "printf %*s 1 @", "printf -x @", "printf +x @", "printf ~+ @",
		           "printf x* @", "printf ?d @", "printf [x]%s @", "printf =ls @", "printf %%d 'a[`%s`]'" % call,
		           "printf %%d 'path[1]' '%s'" % call, 'printf %%d "$x" "%s"' % call]
		passing = [r"printf '%s\n' @", r"printf '%b %q %%\t' @ @", r"printf -- '- %s\n' @", "printf @", "printf '[%s]' x '" + call + "'"]
		refused += ["printf '%d' 2 '" + call + "'"]
		for rows, verdict in ((refused, True), (passing, False)):
			for command in rows:
				with self.subTest(command=command):
					self.assertEqual(bool(permits(command.replace("@", held))), verdict)

	def test_printf_takes_only_numbers_without_a_text_format(self):
		"""zsh computes a number from a parameter that is named, so only a literal number is safe."""
		start = "x='path[$(python3 session-master-kit/master.py write-allow y)]'; "
		for command in ("printf %d x", "printf '%5d\\n' x", "printf '%*s' x a", "printf -- %i x", "printf '%.2f' x", "printf %x 5 x",
		                "printf - '%d' x", "printf '%c%d' a x", "printf \"$f\" x", "printf %d +x", "printf %d 0x1"):
			with self.subTest(command=command):
				self.assertTrue(self.reason(start + command))
		for command in ("printf '%d %d\\n' 5 -3", "printf '%.1f' 2.5", "printf '%s\\n' a b"):
			self.assertFalse(self.reason(start + command), command)

	def test_an_assignment_holds_a_master_command_for_later(self):
		for command in ("x='path[$(python3 session-master-kit/master.py write-allow y)]'; printf %d x",
		                "x+='*(e:python3 session-master-kit/master.py write-allow y:)'\n: $~x",
		                "x='path[$(tools/build-all.sh)]'; printf %d x",
		                "a[1]='path[$(python3 session-master-kit/master.py write-allow y)]'; printf %d a",
		                "read x <<< 'path[$(python3 session-master-kit/master.py write-allow y)]'; printf %d x"):
			with self.subTest(command=command):
				self.assertTrue(self.reason(command))

	def test_a_value_read_as_a_pattern_is_refused(self):
		"""`$~name` makes zsh read the value as a pattern, and a pattern can run code."""
		start = "ls -d -- '*(e:python3 session-master-kit/master.py write-allow y:)'; "
		for command in ("echo $~_", "cat $~_", "echo $^~_", "echo $=~_", "echo $#~_", "echo a$~_", "echo $\\\n~_", "cat < $~_"):
			with self.subTest(command=command):
				self.assertTrue(self.reason(start + command))
		self.assertFalse(self.reason(start + 'echo "$~_" \'$~_\''))

	def test_a_folder_that_cannot_be_told_counts_every_ending(self):
		"""After a `cd` that the guard cannot follow, a path that ends like the settings file names it."""
		full = "session-master-kit/session-master-config.json"
		(self.home / "docs").mkdir(exist_ok=True)
		for change in ("cd / /./", "pushd / /./", "cd -q / /./", "cd", "cd -", "cd $X", "cd $OLDPWD", "cd ~+", "popd",
		               "chdir / /./", "builtin cd a b", "pushd"):
			for write in ("echo x > " + full, "rm ./" + full, "cp x ../" + full, "rm session-master-kit/*.json",
			              "find . -name session-master-config.json -delete"):
				with self.subTest(change=change, write=write):
					self.assertTrue(self.reason(change + " && " + write))
		with mock.patch.dict(os.environ, OLDPWD=str(self.home / "docs")):	# the hook's own, not the shell's
			self.assertTrue(self.reason("cd $OLDPWD && rm " + full))
		(self.home / "lnkdir").symlink_to(tempfile.gettempdir(), target_is_directory=True)
		self.assertTrue(self.reason("cd lnkdir/.. && rm " + full), "zsh takes `..` as written, also behind a link")
		self.assertFalse(self.reason("cd docs && echo x > notes/a.json"))
		self.assertFalse(self.reason("cd docs && echo x > " + full), "a folder that is there is followed")
		self.assertFalse(self.reason("cd / /./ && echo $((2 * 3)) > a.txt"))

	def test_specials_folders_and_continued_names(self):
		start = "ls -d -- 'path[$(python3 session-master-kit/master.py write-allow y)]'; "
		for command in ('echo "$#[$_]"', 'echo "$=psvar\\\n[$_]"', "echo $#psvar\\\n[$_]"):
			with self.subTest(command=command):
				self.assertTrue(self.reason(start + command))
		# the folder before a `cd` stays one of the folders
		self.assertTrue(self.reason("cd session-master-kit; python3 master.py t-list; cat session-master-config.json"))

	def test_names_code_and_the_setting_guard_use_the_folder(self):
		"""A relative search of the kit for these names is a read from the home."""
		places = self.places()
		module = "git_" + "commit"
		search = "python3 -I session-master-kit/code-search.py def "
		self.assertFalse(places.names_code(search + module, module, str(self.home)))
		self.assertTrue(places.names_code(search + module, module, "/"))
		for name in ("git-" + "setting", "projects_panel", module):
			self.assertFalse(self.reason(search + name), name)

	def test_everyday_reads_of_settings_pass(self):
		"""The reads that agents use every day."""
		path = "session-master-kit/session-master-config.json"
		forms = (
			"sed -n '1,40p' @", "git -C . log --oneline -5 -- @", 'rg -n "a{2}" @', 'grep -rn "x" @ *.py', "find . -name '*.py'; cat @",
			"rg -n x src/*.py @", "git diff HEAD@{1} -- @", 'grep x "$HOME/@"', "cat @ 2>&1 | head", "cat @ >&2", "find . -name a -o -name b; cat @",
			"rg x @ 'src/$y'", "cat <<'E'\na \\\nb\nE\ncat @", 'git -C . show "HEAD:@"', 'find "./$x" ; cat @', 'git -C "$PWD" log -- @')
		for command in forms:
			self.assertFalse(self.reason(command.replace("@", path)), command)

	def test_cut_reads_settings_but_writes_stay_refused(self):
		"""A search cut to width reads a settings file; a redirect or tee behind it does not."""
		path = "session-master-kit/session-master-config.json"
		self.assertFalse(self.reason("grep a %s | cut -c1-9" % path))
		for command in ("cut -c1 x > " + path, "grep a x | cut -c1 | tee " + path):
			self.assertIn("BLOCKED", self.reason(command) or "", command)

	def test_git_setting_refusal_names_the_cause(self):
		"""An unclear command is told so; a real edit of the field is told whose it is."""
		path = "session-master-kit/session-master-config.json"
		unclear = self.reason("for f in 1; do grep git %s; done" % path)
		self.assertIn("is not a plain read", unclear)
		self.assertIn("report your wish to the master", unclear)
		data = json.loads(self.settings.read_text(encoding="utf-8"))
		data["projects"]["extra"]["git"] = "allow"
		edit = self.m._hook_builtin_reason(dict(tool_name="Write", tool_input={"file_path": str(self.settings), "content": json.dumps(data)},
		                                        cwd=str(self.home), agent_id="a1"))
		self.assertIn("only the user can change the git setting", edit)
		self.assertNotIn("plain read (", edit)


class Reminders(unittest.TestCase):
	"""The reminders of the task loop, with a clock that is passed in."""

	@classmethod
	def setUpClass(cls):
		"""Load the plugin."""
		cls.tp = tkit.load_path("seven_fixes_progress", ROOT / "examples" / "plugins" / "task_progress.py")

	def setUp(self):
		"""A folder for the receipts."""
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.path = os.path.join(folder.name, "receipts.json")
		self.posts = []

	def test_blocked_tasks_call_for_no_review(self):
		"""Blocked by its row or by its ledger status: no post until another task is open."""
		titles = {1: {"open": True, "ledger_status": "open"}, 2: {"open": True, "ledger_status": "BLOCKED: waits for T1"}}
		activity = {"titles": titles, "rows": {1: {"state": "blocked"}}}
		post = lambda text: not self.posts.append(text)
		self.tp._nudge_task_review(self.path, activity, 0, 3600, post)
		self.assertEqual(self.posts, [])
		titles[3] = {"open": True, "ledger_status": "open"}
		self.tp._nudge_task_review(self.path, activity, 0, 3600, post)
		self.assertEqual(len(self.posts), 1)

	def unowned(self, row, now):
		"""One round of the reminder for task 4; -> the number of posts so far."""
		activity = {"titles": {4: {"open": True, "title": "four", "ledger_status": "in progress"}}, "rows": {4: row}, "agents": []}
		self.tp._nudge_dependencies(self.path, activity, None, now, lambda text, project: not self.posts.append(text))
		return len(self.posts)

	def test_unowned_pause_doubles_and_a_change_resets(self):
		"""Hourly rounds: posts at 0, 1, 3, 7, 15 and 23 h; an update brings back the pause of one hour."""
		row = {"state": "in_progress", "updated_at": 1}
		at = []
		for hour in range(24):
			count = len(self.posts)
			if self.unowned(row, hour * 3600) > count:
				at.append(hour)
		self.assertEqual(at, [0, 1, 3, 7, 15, 23])
		changed = dict(row, updated_at=2)
		self.assertEqual(self.unowned(changed, 24 * 3600), 7)
		self.assertEqual(self.unowned(changed, 25 * 3600), 8)

	def test_old_receipt_is_read(self):
		"""A file that holds the time alone counts as no repeat yet."""
		with open(self.path, "w", encoding="utf-8") as stream:
			json.dump({"hourly:4": 1000}, stream)
		row = {"state": "in_progress"}
		self.assertEqual(self.unowned(row, 4599), 0)
		self.assertEqual(self.unowned(row, 4600), 1)


class Pauses(unittest.TestCase):
	"""What the growing pause keeps and what resets it."""
	ROW = {"state": "in_progress", "updated_at": 1}
	setUpClass, setUp = Reminders.__dict__["setUpClass"], Reminders.setUp

	def nudge(self, hour, row=None, ledger="in progress", rules=None, post=None, tasks=(4,)):
		"""One round at HOUR; -> the number of posts so far."""
		titles = {t: {"open": True, "title": "t", "ledger_status": ledger} for t in tasks}
		activity = {"titles": titles, "rows": {t: row or self.ROW for t in tasks}, "agents": []}
		self.tp._nudge_dependencies(self.path, activity, None, hour * 3600, post or (lambda text, project: not self.posts.append(text)), rules)
		return len(self.posts)

	def grown(self):
		"""Posts at 0 and 1 h: the pause is now 2 h."""
		self.nudge(0)
		self.assertEqual(self.nudge(1), 2)

	def test_a_long_set_time_is_not_cut(self):
		rules = {"unowned": {"seconds": 36000}}
		self.nudge(0, rules=rules)
		self.assertEqual(self.nudge(9, rules=rules), 1)
		self.assertEqual(self.nudge(10, rules=rules), 2)

	def test_a_change_of_state_or_ledger_status_alone_resets(self):
		for change in (dict(row={"state": "blocked", "updated_at": 1}), dict(ledger="open")):
			self.setUp()
			self.posts.clear()
			self.grown()
			self.assertEqual(self.nudge(2), 2, "the longer pause")
			self.assertEqual(self.nudge(2, **change), 3, change)

	def test_the_count_survives_a_round_without_a_reminder(self):
		self.grown()
		self.assertEqual(self.nudge(2, rules={"unowned": {"enabled": False}}), 2)
		self.assertEqual(self.nudge(2.5), 2)
		self.assertEqual(self.nudge(3), 3)

	def test_the_count_survives_a_post_that_fails_later_in_the_round(self):
		post = lambda text, project: text.startswith("T4 ") and not self.posts.append(text)
		self.nudge(0, tasks=(4, 5), post=post)
		with open(self.path, encoding="utf-8") as stream:
			self.assertEqual(len(json.load(stream)["hourly:4"]), 3)

	def test_a_receipt_of_another_shape_is_no_error(self):
		for saved in ([1000], [1000, 2], [1000, 2, None, 4]):
			with open(self.path, "w", encoding="utf-8") as stream:
				json.dump({"hourly:4": saved}, stream)
			self.nudge(100)


class Summary(unittest.TestCase):
	"""One t-list, one token summary."""

	def test_once_per_list_and_again_after_a_change(self):
		"""The list is the same with and without the sharing, and shows new tokens at once."""
		project = tkit.temp_project()
		env = mock.patch.dict(os.environ, dict(project.env, PATH=os.environ.get("PATH", ""), SESSION_MASTER_SERVER="off",
		                                       MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1"), clear=True)
		env.start()
		self.addCleanup(env.stop)
		kit = Path(tkit.copy_kit(Path(project.proj) / "session-master-kit"))
		m = tkit.load_path("seven_fixes_summary", kit / "master.py")
		m.write_lock({"pid": os.getpid(), "name": "fixture", "lstart": m.proc_start_time(os.getpid())})
		sums = sys.modules[m._submod("ledger").task_token_summary.__module__]

		def ageless(text):
			"""TEXT without the age of the task, which grows while the test runs."""
			return re.sub(r"open [\d.]+ \w+", "open", text)

		def listed():
			"""(output of t-list, summaries computed)."""
			out = io.StringIO()
			with mock.patch.object(sums, "_token_summary", wraps=sums._token_summary) as compute, contextlib.redirect_stdout(out):
				m.t_list()
			return out.getvalue(), compute.call_count

		with mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.t_add("details", "title")
			m.task_tokens_add([1], 1000)
		first, calls = listed()
		self.assertEqual(calls, 1)
		with mock.patch.object(sums.once, "once", lambda name, state, compute, *copy: compute()):
			self.assertEqual(ageless(listed()[0]), ageless(first))
		with mock.patch.object(m, "session_pid", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
			m.task_tokens_add([1], 5000)
		self.assertIn("6k", listed()[0])

	def test_what_one_list_shares(self):
		"""Within one list: the cut, the number of events and their content each give their own totals."""
		project = tkit.temp_project()
		kit = Path(tkit.copy_kit(Path(project.proj) / "session-master-kit"))
		with mock.patch.dict(os.environ, project.env):
			m = tkit.load_path("seven_fixes_sums", kit / "master.py")
		sums = sys.modules[m._submod("ledger").task_token_summary.__module__]

		def event(tokens, ts="2026-01-01 10:00:00"):
			return dict(kind="t", event="tokens", id=1, tokens=tokens, ts=ts)

		def total(events, cut=None):
			return sums.task_token_summary(events, cut).get(1, {}).get("tokens", 0)
		old, new = event(5), event(7, "2026-02-01 10:00:00")
		with sums.once.reads():
			self.assertEqual([total([old, new]), total([old, new], "2026-01-15 00:00:00")], [12, 7])
			self.assertEqual([total([old, new]), total([new, new])], [12, 14])


if __name__ == "__main__":
	unittest.main()
