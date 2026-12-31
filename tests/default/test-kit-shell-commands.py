"""The reader of shell text (smk/session/shell_commands.py) and what a command line writes (write_places.shell_writes)."""
import os
import random
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
tkit.load("master")	# puts the package smk of this checkout on the path
from smk.session import shell_commands, write_places  # noqa: E402

plain = shell_commands.plain


def seen(text, cwd="/w", **environment):
	"""[program and words] of every command in TEXT; an unknown value is shown as `?`."""
	return [" ".join([c.name] + [plain(w).replace(shell_commands.UNKNOWN, "?") for w in c.words[1:]]) for c in shell_commands.read(text, cwd, environment)]


class Reader(unittest.TestCase):
	"""read(): which commands a text runs."""

	def check(self, *cases, **environment):
		"""Compare the commands of each (text, expected) pair of CASES."""
		for text, expected in cases:
			self.assertEqual(seen(text, **environment), expected, text)

	def test_statements(self):
		"""Signs end a command, quoted ones do not; comments, redirects and assignments are no words."""
		self.check(
			("a 1; b 2 && c || d & e | f |& g\nh", ["a 1", "b 2", "c", "d", "e", "f", "g", "h"]),
			("a 'x; y' \"z | w\" u\\;v", ["a x; y z | w u;v"]), ("a # b; c\nd#e", ["a", "d#e"]), ("a \\\n b", ["a b"]),
			("A=1 B='x y' cmd a", ["cmd a"]), ("A=1", []), ("a 2>&1 >out 2>>err &>all <in b", ["a b"]), ("/usr/bin/A.exe x", ["a x"]),
			("if a; then b; elif c; then d; else e; fi", ["a", "b", "c", "d", "e"]), ("while a; do b; done", ["a", "b"]), ("! a", ["a"]),
			("for x in 1 2; do a; done", ["a"]), ("case $x in p|q) a 1;; (r) b 2;; esac; c", ["a 1", "r", "b 2", "c"]), ("case $x in (p) a 1;; esac", ["a 1"]),
			("f() { a 1; }; f", ["a 1", "f"]), ("function f { a; }", ["a"]), ("(( a > 3 )) && [[ b > c ]] && d", ["[[ b ]]", "d"]), ("((a 1); b 2)", ["a 1", "b 2"]),
			("rm *(.) x", ["rm * x"]), ("a $'it\\'s' $\"b c\" $", ["a it's b c $"]), ("", []), ("echo \"a\\\"b\\$c\\d\"", ["echo a\"b$c\\d"]))

	def test_nested(self):
		"""Commands inside others: subshells, substitutions, texts for a shell, wrappers, find and xargs."""
		self.check(
			("(a; b) | c", ["a", "b", "c"]), ("a $(b 1) `c 2` \"$(d 3) `e 4`\"", ["b 1", "c 2", "d 3", "e 4", "a ? ? ? ?"]), ("a <(b) >(c)", ["b", "c", "a ? ?"]),
			("sh -c 'a 1; b'", ["sh -c a 1; b", "a 1", "b"]), ("bash -euo pipefail -lc 'a'", ["bash -euo pipefail -lc a", "a"]), ("eval \"a 1\" b", ["eval a 1 b", "a 1 b"]),
			("sh <<E\na 1\nE\nb", ["sh", "a 1", "b"]), ("sh script <<E\na\nE", ["sh script"]), ("bash -s <<< 'a'", ["bash -s", "a"]), ("echo 'a 1' | sh", ["echo a 1", "sh", "a 1"]),
			("cat <<E | zsh\na\nE", ["cat", "zsh", "a"]), ("trap 'a 1' EXIT", ["trap a 1 EXIT", "a 1"]), ("printf 'a\\nb' | sh -", ["printf a\\nb", "sh -", "a", "b"]),
			("sudo -u x -n env A=1 nice -n 5 a 1", ["sudo -u x -n env A=1 nice -n 5 a 1", "env A=1 nice -n 5 a 1", "nice -n 5 a 1", "a 1"]),
			("timeout -k 2 5 a", ["timeout -k 2 5 a", "a"]), ("command -v a", ["command -v a"]), ("command a", ["command a", "a"]), ("nohup -- a", ["nohup -- a", "a"]), ("taskpolicy -b -c utility a 1", ["taskpolicy -b -c utility a 1", "a 1"]),
			("ssh -p 2 h 'a; b'", ["ssh -p 2 h a; b", "a", "b"]), ("ssh h <<E\na\nE", ["ssh h", "a"]),
			("xargs -n1 -I X a X b", ["xargs -n1 -I X a X b", "a b"]), ("xargs -IX a X", ["xargs -IX a X", "a"]), ("exec > log", ["exec"]),
			("find d -name '*.x' -exec a {} \\; -print", ["find d -name *.x -exec a {} ; -print", "a"]))

	def test_more_wrappers(self):
		"""The other programs, find actions and declarations that run or set what follows them."""
		for wrapper in ("doas -u x", "ionice -c 3", "setsid", "caffeinate -t 5"):
			self.assertEqual(seen(wrapper + " a 1")[-1], "a 1", wrapper)
		for action in ("-execdir", "-ok", "-okdir"):
			self.assertEqual(seen("find d %s a 1 \\;" % action)[-1], "a 1", action)
		self.check(("readonly X=a; c $X", ["readonly X=a", "c a"]))
		for name in ("mapfile", "readarray"):
			self.assertEqual(seen("X=a; %s X; c $X" % name)[-1], "c ?", name)
		self.assertIn("p", shell_commands.read("p |& xargs c", "/w")[-1].fed)
		for action in ("-execdir", "-ok", "-okdir"):	# the words of the action are no part of the search
			writes = write_places.shell_writes(shell_commands.read("find a -name x %s grep -o z {} \\; -delete" % action, "/w"))
			self.assertEqual([w.only for w in writes], [("x",)], action)

	def test_here_documents(self):
		"""The text of a here-document is no command unless a shell gets it, and reading goes on behind it."""
		self.check(
			("a <<E > out && b\nx; y\n E\nE\nc", ["a", "b", "c"]), ("a <<-'E'\n\tx\n\tE\nc", ["a", "c"]), ("a <<A <<B\n1\nA\n2\nB\nc", ["a", "c"]),
			("a \"$(cat <<'E'\nit's\nE\n)\" && b", ["cat", "a ?", "b"]), ("a <<E\nnever closed", ["a"]), ("a <<E\nx\nEE\nE\nb", ["a", "b"]))
		command = shell_commands.read("a <<A <<B\n1\nA\n2\nB\n", "/w")[0]
		self.assertEqual(command.text, "2\n")
		self.assertEqual(shell_commands.read("a <<A\n1\nA\nb", "/w")[0].text, "1\n")

	def test_values(self):
		"""Variables that the text or the environment sets, arrays, loops; the rest is unknown."""
		self.check(
			("X=a/b; c $X/d \"${X}e\" '$X'", ["c a/b/d a/be $X"]), ("export X=1 Y; c $X $Y", ["export X=1 Y", "c 1 ?"]), ("c $X $! $1 ${X:-y} $((1+2))", ["c ? ? ? y ?"]), ("X=a; c ${X:-y} ${X:+y} ${Y-$(d)}", ["d", "c a ? ?"]),
			("for x in a b; do c $x; done", ["c {a,b}"]), ("for x in a; do c $x; done", ["c a"]), ("a=(x \"y z\"); c ${a[@]} ${a[*]}", ["c {x,y z} {x,y z}"]),
			("a=(\"\" # it's\nx); c", ["c"]), ("cd d; c $PWD", ["cd d", "c /w/d"]))
		self.check(("c $X", ["c x*"]), X="x*")
		self.assertEqual(shell_commands.read("c $X 'a*' *", "/w", {"X": "x*"})[0].words[1:], [shell_commands.literal("x*"), shell_commands.literal("a*"), "*"])

	def test_folder(self):
		"""cd counts for what follows in the same shell; an unknown folder is None."""
		for text, folders in (("a; cd x; b", ["/w", "/w", "/w/x"]), ("(cd x; a); b", ["/w", "/w/x", "/w"]), ("cd /; a", ["/w", "/"]), ("cd -P x && a", ["/w", "/w/x"]),
		                      ("cd $X; a", ["/w", None]), ("cd -; a", ["/w", None]), ("pushd x; a; popd; b", ["/w", "/w/x", "/w/x", "/w"]), ("cd x; cd -; a", ["/w", "/w/x", "/w"]), ("cd ../v/$X; a", ["/w", "/w/../v/" + shell_commands.UNKNOWN]),
		                      ("sh -c 'cd x; a'; b", ["/w", "/w", "/w/x", "/w"]), ("eval 'cd x'; a", ["/w", "/w", "/w/x"]), ("$(cd x; a); b", ["/w", "/w/x", "/w", "/w"]),
		                      ("cd; a", ["/w", os.path.expanduser("~")]), ("ssh h 'a'; b", ["/w", None, "/w"])):
			self.assertEqual([c.cwd for c in shell_commands.read(text, "/w")], folders, text)
		self.assertEqual([c.remote for c in shell_commands.read("ssh h 'a'; b", "/w")], [False, True, False])

	def test_output(self):
		"""names and fed tell from which commands the words of a command come."""
		def last(text):
			"""The last command of TEXT called c."""
			return [c for c in shell_commands.read(text, "/w") if c.name == "c"][-1]
		for text in ("c $(p | q)", "X=$(p | q); c $X", "for x in $(p | q); do c $x; done", "p | q | while read -r x; do c $x; done", "while read x; do c $x; done < <(p | q)",
		             "X=`p | q`; c \"${X:-1}\"", "a=($(p | q)); c ${a[0]}", "read x <<< $(p | q); c $x", "export X=$(p | q); c $X", "sudo c $(p | q)"):
			self.assertLessEqual({"p", "q"}, last(text).names, text)
		for text in ("p | q | xargs -n1 c", "(p; q) | xargs c", "sudo p | q | xargs c", "for x in 1; do p; q; done | xargs c", "{ p; q; } | xargs sudo c"):
			self.assertLessEqual({"p", "q"}, last(text).fed | last(text).names, text)
		for text in ("p; q; c $X", "X=1; p | q; c $X", "p | q; xargs c", "X=$!; p; q; c $X"):
			self.assertFalse({"p", "q"} & (last(text).names | last(text).fed), text)

	def test_code(self):
		"""The text of a Python call; a script file has none."""
		for text, code in (("python3 -c 'x = 1'", "x = 1"), ("/usr/bin/python3.12 -I - <<E\nx\nE", "x\n"), ("sudo python -Ic x", "x"), ("python3 a.py <<E\nx\nE", ""),
		                   ("python3 -m a", ""), ("python3 - a b <<E\nx\nE", "x\n"), ("python3 -Wd -c x", "x"), ("echo 'x' | python3", "x"), ("pythonic -c x", "")):
			self.assertEqual(shell_commands.read(text, "/w")[-1].code, code, text)

	def test_line_breaks_in_a_pipeline(self):
		"""A line break, blanks and a comment behind `|` do not end it."""
		for text in ("p |\n  xargs c", "p |& \n\n xargs c", "p | # why\n\txargs c", "p \\\n | xargs c", "p |\n while read x; do c $x; done", "p |\n{ read x; c $x; }"):
			c = [c for c in shell_commands.read(text, "/w") if c.name == "c"][-1]
			self.assertIn("p", c.fed | c.names, text)
		self.assertFalse(shell_commands.read("p &&\nxargs c", "/w")[-1].fed)

	def test_texts_that_a_shell_gets(self):
		"""Options with values, arguments, /dev/stdin and `source`; substitutions in here-documents and default values; wrappers with long options."""
		for text in ("bash -o pipefail <<E\na 1\nE", "bash -s foo <<E\na 1\nE", "bash /dev/stdin <<E\na 1\nE", "source /dev/stdin <<E\na 1\nE", ". /dev/stdin <<< 'a 1'", "cat <<E\n$(a 1)\nE", "cat <<E\n`a 1`\nE",
		             "x \"${X:-$(a 1)}\"", "x ${X:=`a 1`}", "timeout --signal KILL 5 a 1", "timeout --sig KILL 5 a 1", "nice --adjustment 5 a 1", "xargs --max-args 2 a 1", "env -S 'a 1'", "env --split-string='a 1'", "env -iS 'a 1'",
		             "sudo -nu root a 1", "flock -w 5 l a 1", "flock l -c 'a 1'", "watch -n 2 a 1", "arch -arm64 a 1", "su me -c 'a 1'", "parallel -j 4 a 1 ::: b", "p | parallel 'a 1; b'", "bash <<< \"a 1\""):
			self.assertIn("a 1", seen(text), text)
		for text in ("cat <<'E'\n$(a 1)\nE", "cat <<\\E\n`a 1`\nE", "cat <<E\n\\$(a 1)\nE", "bash r <<E\na 1\nE", "echo 'a 1' | cat", "x '${X:-$(a 1)}'"):
			self.assertNotIn("a 1", seen(text), text)

	def test_scripts_of_the_same_text(self):
		"""A file that the text writes and then runs is read, one that it only writes is not."""
		for text in ("sh r", "bash -x ./r", "./r", "$PWD/r", "bash < r", "cat r | sh", ". ./r", "cd d; sh ../r", "nice sh r x", "chmod +x r; ./r"):
			for write in ("cat > r <<E\na 1\nE\n", "printf 'a 1' > r; ", "echo 'a 1' | tee r\n", "echo b > r; echo 'a 1' >> r; "):
				self.assertIn("a 1", seen(write + text), write + text)
		self.assertNotIn("a 1", seen("echo 'a 1' > r; cat r; sh q; echo r"))
		self.assertEqual(shell_commands.read("echo 'x = 1' > r.py; python3 r.py", "/w")[-1].code, "x = 1")
		self.assertEqual(seen("echo 'sh r' > r; sh r"), ["echo sh r", "sh r", "sh r"], "one that runs itself is read once")

	def test_damaged_texts(self):
		"""No text ends the reader or what looks at its commands with an error, and what stands before the damage counts."""
		for end in ("cat <<a=(", "x \0 y", "${", "$((", "a=(b", "<<", "case x in", "find -exec"):
			self.assertEqual(seen("a 1\n" + end)[0], "a 1", end)
		pieces = ("$(", "`", ")", "(", "{", "}", "<<E\n", "\nE\n", "<<<", "'", '"', "\\", "|", "&&", ";", "\n", "for a in", "do", "done", "case x in", "esac", "[[", "]]", "cp a", "mv", "rm", "tar xf", "-t", "-C", "xargs", "find", "-exec",
		          "sudo", "--", "env -S", "ssh", "eval", "python3 -c", "$", "${a", "$'", "((", "))", "*", "[!", "..", "/", ">", ">&", "<(", "a=(", "sh", "a+=(", "{a,b}", "\0", "\udcff", "\ue00f", "\n#", "=")
		chance = random.Random(1)
		for _ in range(3000):
			text = chance.choice(("", " ")).join(chance.choice(pieces) for _ in range(chance.randrange(1, 14)))
			try:
				write_places.shell_writes(shell_commands.read(text, "/w", {}))
			except Exception as error:
				self.fail("%r: %r" % (text, error))

	def test_unfinished_text(self):
		"""A part of a script, unclosed quotes and brackets: what follows them is read, and quickly."""
		self.assertIn("a 1", seen("it's; a 1"))
		self.assertIn("a 1", seen("x \"y; a 1"))
		self.assertIn("a 1", seen("$(x; a 1"))
		self.assertIn("a 1", seen("`x; a 1"))
		for text in ('"$(' * 400, '"$(' * 20, "(" * 3000, "$(" * 3000 + "a", '"' * 4001, "a=(" * 500, "`" * 501, "a <<E " * 500, "((" * 500, "{" * 500 + "," * 500, "\\"):
			start = time.process_time()
			shell_commands.read(text, "/w")
			self.assertLess(time.process_time() - start, 25, text[:20])
		for part, commands in (('x "y; z" ', 2), ("x $(b) ", 3002), ("(b);", 3001)):
			found = seen(part * 3000 + "\na 1")
			self.assertEqual((found[-1], len(found)), ("a 1", commands), "a long text is read to its end")


class Writes(unittest.TestCase):
	"""shell_writes(): what a command line writes."""

	def setUp(self):
		"""A folder `w` with a folder `d` in it."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.w = Path(tmp.name).resolve() / "w"
		(self.w / "d").mkdir(parents=True)

	def writes(self, text, **environment):
		"""The writes of TEXT in the folder `w` as short texts: path, `!` for all below it, `[patterns]`, `<source`."""
		out = []
		for w in write_places.shell_writes(shell_commands.read(text, str(self.w), environment)):
			path, source = (os.path.relpath(plain(p), self.w).replace(shell_commands.UNKNOWN, "?") if p else "" for p in (w.path, w.source))
			out.append(path + ("!" if w.whole else "") + ("[%s]" % ",".join(w.only) if w.only else "") + ("<" + source if source else ""))
		return out

	def check(self, *cases):
		"""Compare the writes of each (text, expected) pair of CASES."""
		for text, expected in cases:
			self.assertEqual(self.writes(text), expected, text)

	def reach(self, text, place):
		"""True when one of the writes of TEXT can change PLACE in the folder `w`."""
		place = write_places.comparable(shell_commands.literal(str(self.w / place)))
		return any(write_places.reaches(w, write_places.comparable(w.path), place) for w in write_places.shell_writes(shell_commands.read(text, str(self.w))))

	def test_one_command(self):
		"""Redirects and the commands that write their operands."""
		self.check(
			("a > x 2>>y >&2 &>z 3>&-", ["x", "y", "z"]), ("a > {x,y}", ["y", "x"]), ("[[ a > b ]] && c > d", ["d"]), ("rm -rf x y", ["x!", "y!"]), ("rm -- -x", ["-x!"]), ("rmdir x", ["x"]),
			("touch -r a x", ["x"]), ("mkdir -m 755 -p x d", ["x"]), ("tee -a x < y", ["x"]), ("chmod 644 x", ["x"]), ("chmod --reference=a x", ["x"]),
			("truncate -s 0 x", ["x"]), ("unlink x", ["x"]), ("dd if=a of=x bs=1", ["x"]), ("cat x; ls > /dev/null; grep a x", [os.path.relpath("/dev/null", self.w)]),
			("ssh h 'rm x' > y", ["y"]), ("rm $X/y; rm ''", []), ("cd $X; rm y; rm /q", [os.path.relpath("/q", self.w) + "!"]), ("(cd d; rm x); rm y", ["d/x!", "y!"]),
			("sudo sh -c 'rm x'", ["x!"]), ("rm x*", ["x*!"]))
		self.assertEqual(self.writes("rm $X/y ~/z", X="../v"), ["../v/y!", os.path.relpath(os.path.expanduser("~/z"), self.w) + "!"])

	def test_copies(self):
		"""cp, mv, ln, install and rsync: the target, the source that goes away or gets a second name, options and folders."""
		self.check(
			("cp a x", ["x<a"]), ("cp a b/ d", ["d/a<a", "d/b<b"]), ("cp a new/", ["new/a<a"]), ("cp a b new", ["new/a<a", "new/b<b"]), ("cp -r a/. d", ["d<a"]), ("cp -r .. x", ["x<.."]), ("cp -t d a", ["d/a<a"]),
			("cp --target-directory d a", ["d/a<a"]), ("cp --target-directory=d a", ["d/a<a"]), ("cp -T a d", ["d<a"]), ("cp -l a x", ["x<a", "a"]), ("cp -p a x", ["x<a"]), ("cp a", []),
			("mv a x", ["x<a", "a!"]), ("mv a b d", ["d/a<a", "a!", "d/b<b", "b!"]), ("ln a x", ["x<a", "a"]), ("ln ../a", ["a<../a", "../a"]), ("ln -s ../a x", ["x<../a"]),
			("ln -s ../a d/", ["d/a<a"]), ("install -m 755 a d", ["d/a<a"]), ("install -d a b", ["a", "b"]), ("rsync -a a/ d/", ["d<a"]), ("rsync -a a d/", ["d/a<a"]),
			("rsync -a --delete --exclude q a/ d", ["d<a", "d!"]), ("rsync -a --del a/ d", ["d<a", "d!"]), ("rsync -a a h:d", []), ("rsync -e ssh h:a d", ["d/h:a<h:a"]), ("cp a $X", []))

	def test_link_of_the_same_text(self):
		"""A path through a link that the text made before counts as the place the link leads to."""
		self.check(("ln -s ../v x; rm x/y", ["x<../v", "../v/y!"]), ("ln -s ../v d; echo > d/v/y", ["d/v<v", "v/y"]), ("ln -sfn /v x && cd x && rm y", ["x<" + os.path.relpath("/v", self.w), os.path.relpath("/v/y", self.w) + "!"]),
		           ("ln -s v x; rm xx/y", ["x<v", "xx/y!"]), ("rm x/y; ln -s v x", ["x/y!", "x<v"]))

	def test_edits(self):
		"""sed and perl in place, patch, tar and unzip."""
		self.check(
			("sed -i 's/a/b/' x y", ["x", "y"]), ("sed -i '' -e 's/a/b/' x", ["x"]), ("sed -n -i.bak -f s x", ["x"]), ("sed --in-place=.b 's/a/b/' x", ["x"]), ("sed -Ei 's/a/b/' x", ["x"]),
			("sed -n 's/a/b/p' x", []), ("sed -e 's/i/b/' x", []), ("perl -pi -e 's/a/b/' x", ["x"]), ("perl -i.bak -E 'say' x", ["x"]), ("perl -e 'print' x", []), ("perl -Mstrict -e 1 x", []),
			("patch -p1 < x", ["."]), ("patch -p1 -d d -i ../q", ["d"]), ("patch --directory=d f", ["d", "d/f"]), ("patch --dry-run -p1", []),
			("tar -xzf a.tgz -C d", ["d"]), ("tar xf a", ["."]), ("tar --extract -f a --directory d", ["d"]), ("tar -czf a.tgz extra", ["a.tgz"]), ("tar cf - extra", []), ("tar --create --file=d/a.tar b", ["d/a.tar"]), ("patch -o x a p", ["x"]), ("tar tf x", []), ("tar -xf a --list", []),
			("unzip -o a.zip -d d", ["d"]), ("unzip a.zip", ["."]), ("unzip -l a.zip", []))

	def test_find_and_xargs(self):
		"""What find finds, and what another command prints for xargs."""
		self.check(
			("find ../v -name '*.x' -delete", ["../v![*.x]"]), ("find -L a b -type f -delete", ["a!", "b!"]), ("find -delete", [".!"]), ("find a ! -name x -delete", ["a!"]), ("find a -name x -prune -o -delete", ["a!"]), ("find a -name x -o -type f -delete", ["a!"]),
			("find a \\( -name x -o -type l \\) -delete", ["a!"]), ("find a ! \\( -name x -o -name y \\) -delete", ["a!"]), ("find a \\( -name x -o -name y \\) -type f -delete", ["a![x,y]"]), ("find a -name x \\( -type f -o -type l \\) -delete", ["a![x]"]),
			("find a -name x -prune -exec rm -rf {} +", ["a![x]"]), ("find a -name x -prune -o -name y -exec grep -o z {} \\; -delete", ["a![x,y]"]), ("find a -name x -not -path './b/*' -delete", ["a![x]"]), ("find a -name x", []),
			("find a -iname x -exec rm {} +", ["a![x]"]), ("find a -exec grep q {} \\;", []), ("find a -exec sed -i 's/a/b/' {} +", ["a!"]), ("find a -exec mv {} d \\;", ["d/?", "a!"]),
			("find a -exec cp {} d/ \\;", ["d/?"]), ("find a -name x | xargs rm -f", ["a![x]"]), ("ls a/* | xargs rm", ["a/*"]), ("grep -l q a | xargs -I % mv % d", ["d/?", "a"]), ("ls a | xargs rm -r", ["a!"]), ("echo a | xargs echo", []),
			("find a -exec sh -c 'grep q \"$1\" && rm \"$1\"' _ {} \\;", ["a!"]), ("find a -name x | xargs -I{} bash -c 'mv {} d'", ["d/x", "d/{}<{}", "{}!", "a![x]"]))

	def test_python(self):
		"""Paths that a Python text names where it writes."""
		self.check(
			("python3 -c \"open('x','w')\"", ["x"]), ("python3 -c \"open('x', mode='ab'); open('y', 'r+')\"", ["x", "y"]), ("python3 -c \"open('x', encoding='utf-8', mode='w'); open('y', newline='', mode='a')\"", ["x", "y"]), ("python3 -c \"open('x'); open('y','rb'); open('z', encoding='utf-8')\"", []),
			("python3 <<E\nPath('x').write_text('')\nPath(\"y\") . unlink()\nPath('q').read_text()\nPath('z').open('w')\nPath('q').open('r')\nE", ["x", "y", "z"]),
			("python3 -c \"import os; os.remove('x'); shutil.rmtree(r'y'); os.listdir('q')\"", ["x", "y"]), ("python3 -c \"shutil.copy('q', 'x'); os.link(q, 'y')\"", ["x", "y"]),
			("python3 -c \"os.rename('x', 'y')\"", ["x", "y"]), ("python3 -c \"shutil.copy2(q, 'x'); shutil.copyfile(q, 'y'); shutil.copytree(q, 'z')\"", ["x", "y", "z"]), ("cat <<E\nopen('x','w')\nE", []))

	def test_many_choices(self):
		"""`{a,b}` in large numbers: nothing is lost where the count stops."""
		self.assertEqual(sorted(write_places._choices("{a,b}{c,d}")), ["ac", "ad", "bc", "bd"])
		many = write_places._choices("{a,b}" * 20)
		self.assertGreaterEqual(len(many), 100)
		self.assertTrue({w[0] for w in many} >= {"a", "b"} and all(re.sub(r"\{a,b\}", "a", w).strip("ab") == "" for w in many))

	def test_unknown_parts(self):
		"""An unknown part of a path is a wildcard; an operand that commands print is what they name; one that begins unknown is left out."""
		self.check(
			("rm ../v/$X", ["../v/?!"]), ("echo > ../v/a-$(date +%s).log", ["../v/a-?.log"]), ("mkdir ../v/`id`", ["../v/?"]), ("cd ../v/$X; touch a", ["../v/?/a"]), ("for i in $(seq 3); do echo > ../v/f$i; done", ["../v/f?"]),
			("rm $(find ../v -name '*.x')", ["../v![*.x]"]), ("rm $(echo ../v/a)", ["../v/a"]), ("rm -rf `ls ../v/a`", ["../v/a!"]), ("for f in $(ls ../v); do rm ../v/$f; done", ["../v/*!"]), ("cd $(echo ../v); rm a", ["../v/a!"]),
			("cd d && ls; cd -; rm a", ["a!"]), ("cd ../v; cd ../w; cd -; rm a", ["../v/a!"]), ("rm $X; rm $(cat a); rm \"$X/b\"", ["a"]))

	def test_sources_with_wildcards(self):
		"""A wildcard in a source stands for the files that are there, not for a name in the target."""
		for name in ("a.md", "b.txt"):
			(self.w / "d" / name).touch()
		for text in ("cp d/* e/", "cp d/*.md e/", "mv d/a* e/", "rsync -a d/*.md e/", "cp -r d/*.md e", "rsync -a --remove-source-files d/ e/"):
			(self.w / "e").mkdir(exist_ok=True)
			self.assertTrue(self.reach(text, "e/a.md"), text)
			self.assertFalse(self.reach(text, "e/c.md"), text)
		self.assertTrue(self.reach("mv d/*.md e/", "d/a.md"))
		self.assertTrue(self.reach("rsync -a --remove-source-files d/ e/", "d/a.md"))
		self.assertFalse(self.reach("cp d/*.md e/", "d/a.md"))

	def test_links_behind_wildcards(self):
		"""A wildcard that fits a link is judged by the place the link leads to."""
		(self.w / "v").mkdir()
		(self.w / "l1").symlink_to(self.w / "v")
		for text in ("rm l*/x", "cp a l?/x", "echo > {l,m}1/x", "rm */x"):
			self.assertTrue(self.reach(text, "v/x"), text)
		self.assertFalse(self.reach("rm k*/x; rm l*", "v/x"))

	def test_reaches(self):
		"""Which place a write can change: at it, in it, above it; wildcards, name patterns, sources."""
		Write = write_places.Write
		(self.w / "src" / "b").mkdir(parents=True)
		for path, extra, place, folder, expected in (
				("/a/b", {}, "/a/b", False, True), ("/a/b", {}, "/a/c", False, False), ("/a/b/c", {}, "/a/b", False, False), ("/a/b/c", {}, "/a/b", True, True), ("/a", {}, "/a/b", True, False),
				("/a", {"whole": True}, "/a/b", False, True), ("/a", {"whole": True, "only": ("b*",)}, "/a/b", False, True), ("/a", {"whole": True, "only": ("b",)}, "/a/b/c", False, True),
				("/a", {"whole": True, "only": ("c",)}, "/a/b", False, False), ("/a", {"source": str(self.w / "src")}, "/a/b", False, True), ("/a", {"source": str(self.w / "src")}, "/a/c", False, False),
				("/a/*", {}, "/a/b", False, True), ("/a/*/c", {}, "/a/b", True, True), ("/a/x*", {}, "/a/b", False, False), ("/*", {}, "/a/b", False, False), ("/*", {"whole": True}, "/a/b", False, True),
				("/a/**/d", {}, "/a/b/c/d", False, True), ("/a/**/d", {}, "/a/d", False, True), ("/a/**", {}, "/a/b/c", False, True), ("/a/[^x]", {}, "/a/b", False, True), ("/a/[^b]", {}, "/a/b", False, False),
				("/a/*/../b", {}, "/a/b", False, True), ("/a/x/../b", {}, "/a/b", False, True), ("/a//./b", {}, "/a/b", False, True), ("/a/*/./", {}, "/a/b", False, True), ("/x/b", {}, "/a/b", True, False)):
			write = Write(path, **extra)
			parts = write_places.comparable(shell_commands.literal(place))
			self.assertEqual(write_places.reaches(write, write_places.comparable(path), parts, folder), expected, (path, extra, place, folder))
		self.assertEqual(write_places.comparable(shell_commands.literal(str(self.w / "a*"))), write_places.PC.path_key(str(self.w)).split("/") + ["a*"], "a quoted sign is no wildcard")


if __name__ == "__main__":
	unittest.main()
