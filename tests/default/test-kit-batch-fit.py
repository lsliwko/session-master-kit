#!/usr/bin/env python3
"""`master.py batch fit`: patches against the project and against each other, the join order, patches made on top of other ones,
removed names that another patch uses, and the lines of the task loop. Temp folders only.
Usage: python3 -I test-kit-batch-fit.py [KIT_ROOT]"""
import difflib
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from batch_fixture import BatchCase, ENV, PROJ, T, run, tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
import subprocess  # noqa: E402

BASE = "".join("v%d = %d\n" % (i, i) for i in range(30))


class Fit(BatchCase):
	"""Which finished patches fit together."""
	def setUp(self):
		super().setUp()
		tkit.write(os.path.join(PROJ, "big.py"), BASE)

	def tearDown(self):
		os.remove(os.path.join(PROJ, "big.py"))

	def patch(self, name, *files, context=3):
		"""Write the patch NAME from (file, text before, text after) triples."""
		path = os.path.join(T, name + ".patch")
		tkit.write(path, "".join("".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), "a/" + rel if a else "/dev/null",
		                                                      "b/" + rel, n=context)) for rel, a, b in files))
		return path

	def edit(self, name, old, new, text=BASE, rel="big.py"):
		return self.patch(name, (rel, text, text.replace(old, new, 1)))

	def test_patches_that_fit(self):
		a = self.edit("a", "v3 = 3", "v3 = 'a'")
		b = self.edit("b", "v20 = 20", "v20 = 'b'")
		out = self.ok("batch", "fit", a, b)
		self.assertIn("the 2 patch(es) fit together", out)
		self.assertIn("join order: a.patch, b.patch", out)
		self.assertEqual(tkit.read(os.path.join(PROJ, "big.py")), BASE)

	def test_conflict_names_both_file_and_line(self):
		a = self.edit("a", "v3 = 3", "v3 = 'a'")
		b = self.edit("b", "v3 = 3", "v3 = 'b'")
		out = self.fail_with("batch", "fit", a, b)
		self.assertRegex(out, r"conflict between a\.patch and b\.patch: big\.py: conflict at line 1 ")
		self.assertIn("b.patch does not join after a.patch: big.py: conflict at line 1 ", out)
		self.assertIn("join order: a.patch\n", out)
		self.assertNotIn("join a.patch before", out)
		self.assertNotIn("on top", out)

	def test_every_file_in_conflict_is_named(self):
		a = self.patch("a", ("big.py", BASE, BASE.replace("v3 = 3", "v3 = 'a'")), ("calc.py", "def add(a, b):\n\treturn a + b\n", "def add(a, b):\n\treturn 1\n"))
		b = self.patch("b", ("big.py", BASE, BASE.replace("v3 = 3", "v3 = 'b'")), ("calc.py", "def add(a, b):\n\treturn a + b\n", "def add(a, b):\n\treturn 2\n"))
		out = self.fail_with("batch", "fit", a, b)
		line = next(x for x in out.splitlines() if x.startswith("conflict between"))
		self.assertIn("big.py: conflict", line)
		self.assertIn("calc.py: conflict", line)

	def test_patch_made_on_top_of_another_is_no_conflict(self):
		first = BASE.replace("v3 = 3", "v3 = 'a'")
		a = self.patch("a", ("big.py", BASE, first))
		b = self.edit("b", "v3 = 'a'", "v3 = 'b'", first)
		out = self.ok("batch", "fit", b, a)
		self.assertIn("b.patch is made on top of a.patch: join a.patch first", out)
		self.assertIn("join order: a.patch, b.patch", out)
		self.assertNotIn("conflict", out)
		self.assertNotIn("does not", out)

	def test_patch_on_top_of_two(self):
		both = BASE.replace("v3 = 3", "v3 = 'a'").replace("v15 = 15", "v15 = 'c'")
		a = self.edit("a", "v3 = 3", "v3 = 'a'")
		c = self.edit("c", "v15 = 15", "v15 = 'c'")
		b = self.patch("b", ("big.py", both, both.replace("v3 = 'a'", "v3 = 0").replace("v15 = 'c'", "v15 = 0")))
		out = self.ok("batch", "fit", b, a, c)
		self.assertIn("join order: a.patch, c.patch, b.patch", out)

	def test_order_matters(self):
		# b has the line that a changes as context, a has no context at all: only b before a works
		a = self.patch("a", ("big.py", BASE, BASE.replace("v5 = 5", "v5 = 'a'")), context=0)
		b = self.edit("b", "v7 = 7", "v7 = 'b'")
		out = self.ok("batch", "fit", a, b)
		self.assertIn("join b.patch before a.patch; the other way round: big.py: conflict at line", out)
		self.assertIn("join order: b.patch, a.patch", out)
		self.assertNotIn("conflict between", out)

	def test_patch_that_does_not_fit_the_project(self):
		a = self.edit("a", "v3 = 'old'", "v3 = 'a'", BASE.replace("v3 = 3", "v3 = 'old'"))
		out = self.fail_with("batch", "fit", a)
		self.assertIn("a.patch does not fit the project: big.py: conflict at line", out)

	def test_broken_patch_is_named(self):
		bad = os.path.join(T, "bad.patch")
		tkit.write(bad, "nonsense\n")
		out = self.fail_with("batch", "fit", bad, self.edit("a", "v3 = 3", "v3 = 'a'"))
		self.assertIn("bad.patch: not checked", out)
		self.assertIn("join order: a.patch", out)
		self.assertIn("no such patch", self.fail_with("batch", "fit", bad + ".gone"))
		self.assertIn("usage", self.fail_with("batch", "fit", "--x"))

	def test_same_names_are_told_apart(self):
		for folder in ("one", "two"):
			os.makedirs(os.path.join(T, folder), exist_ok=True)
		a = self.edit("one/x", "v3 = 3", "v3 = 'a'")
		b = self.edit("two/x", "v20 = 20", "v20 = 'b'")
		self.assertIn("join order: one/x.patch, two/x.patch", self.ok("batch", "fit", a, b))

	def removed(self, use, define="def name():\n\treturn 'x'\n", gone="def title():\n\treturn 'x'\n"):
		"""Patch a renames the function of calc.py, patch b adds the line USE."""
		calc = tkit.read(os.path.join(PROJ, "calc.py"))
		a = self.patch("a", ("calc.py", calc, calc.replace(define, gone)))
		b = self.patch("b", ("other.py", "", use))
		return self.ok("batch", "fit", a, b)

	def test_renamed_name_that_another_patch_uses(self):
		out = self.removed("import calc\ncalc.name()\n")
		self.assertIn("warning: a.patch removes or renames `name` (calc.py), b.patch adds a use of it (other.py)", out)
		self.assertNotIn("fit together", out)
		out = self.ok("batch", "fit", os.path.join(T, "b.patch"), os.path.join(T, "a.patch"))
		self.assertIn("warning: a.patch removes or renames `name`", out)

	def test_no_warning_without_a_use(self):
		for use in ("rename = 1\n", "# calc.name() is gone\n", "def name():\n\tpass\nname()\n"):
			self.assertNotIn("warning", self.removed(use), use)

	def test_changed_signature_is_no_removal(self):
		out = self.removed("calc.name(1)\n", gone="def name(x=0):\n\treturn 'x'\n")
		self.assertNotIn("warning", out)

	def test_java_method_and_constant(self):
		java = "class A {\n\tpublic static int total(int a) {\n\t\treturn a;\n\t}\n\tstatic final int LIMIT = 3;\n}\n"
		tkit.write(os.path.join(PROJ, "A.java"), java)
		self.addCleanup(os.remove, os.path.join(PROJ, "A.java"))
		a = self.patch("a", ("A.java", java, java.replace("total", "sum").replace("LIMIT", "MOST")))
		b = self.patch("b", ("B.java", "", "class B {\n\tint x = A.total(A.LIMIT);\n}\n"))
		out = self.ok("batch", "fit", a, b)
		self.assertIn("`total`", out)
		self.assertIn("`LIMIT`", out)

	def test_listed_changes_and_copies(self):
		self.assertIn("no finished change is listed", self.ok("batch", "fit"))
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.change("b", "calc.py", "return 'x'", "return 'z'")
		out = self.fail_with("batch", "fit")
		self.assertIn("conflict between a and b: calc.py", out)

	def loop(self):
		code = ("import os, runpy, sys; runpy.run_path(os.path.join(sys.argv[1], 'master.py'), run_name='m'); "
		        "from smk.upkeep import batch; print(chr(10).join(batch.loop_lines()))")
		r = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(PROJ, "session-master-kit")], capture_output=True, text=True,
		                   env=ENV, cwd=PROJ)
		self.assertEqual(r.returncode, 0, r.stderr)
		return r.stdout

	def test_loop_only_when_a_patch_file_changed(self):
		self.change("a", "calc.py", "return 'x'", "return 'y'")
		self.assertEqual(self.loop().strip(), "")	# nothing to act on
		self.change("b", "calc.py", "return 'x'", "return 'z'")
		self.assertIn("batch fit [home]: conflict between a and b", self.loop())
		self.assertEqual(self.loop().strip(), "")
		calc = tkit.read(os.path.join(PROJ, "calc.py"))
		self.patch("b", ("calc.py", calc, calc.replace("return 'x'", "return 'w'")))
		self.assertIn("conflict between a and b", self.loop())


if __name__ == "__main__":
	unittest.main()
