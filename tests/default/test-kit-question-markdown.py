#!/usr/bin/env python3
"""Markdown in questions: links, literal characters and raw HTML of the page's renderer, and paths set in bold.

The cases that parse Markdown need marked's browser build: SMK_TEST_MARKED=/path/marked.umd.js; without it they are skipped.
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
KIT = ROOT / "session-master-kit"
ASSETS = KIT / "assets/v2"
HARNESS = next(node.value.value for node in ast.parse(Path(__file__).with_name("test-kit-project-names.py").read_text(encoding="utf-8")).body
               if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PAGE_HARNESS")
MARKED = os.environ.get("SMK_TEST_MARKED")


class Renderer(unittest.TestCase):
	"""The page's own functions, run by node."""

	def node(self, body):
		"""Run JavaScript with node and return the result; skip without node."""
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		with tempfile.TemporaryDirectory() as folder:
			script = Path(folder, "page.js")
			script.write_text(HARNESS + body, encoding="utf-8")
			done = subprocess.run([node, str(script), str(ASSETS / "app.js")], capture_output=True, text=True, timeout=300)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def render(self, *cases):
		"""HTML of each (text, parts) case."""
		if not MARKED:
			self.skipTest("SMK_TEST_MARKED is not set")
		return self.node("""win.marked = require(%s);
print(%s.map(([text, parts]) => vm.runInContext('mdRender', stub)(text, parts, r => '/file?reference=' + encodeURIComponent(r))));"""
		                 % (json.dumps(MARKED), json.dumps([[c, []] if isinstance(c, str) else list(c) for c in cases])))

	def test_cache_choices_and_cells(self):
		"""The cache is bounded and keyed by the links too; fenced code keeps its lines; a bare address ends at the cell border."""
		out = self.node("""win.marked = {Marked: class { use() {} parse(source) { return source; } }};
const render = vm.runInContext('mdRender', stub), url = r => '/f?' + r;
const plain = render('see a.md', [], url), linked = render('see a.md', [{text: 'a.md', reference: 'a.md'}], url);
for (let i = 0; i <= 500; i++) render('t' + i, [], url);
const row = '|http://h.test/x|y|';
print({linked: plain !== linked, size: vm.runInContext('mdCache.size', stub), fence: vm.runInContext('mdChoiceLines', stub)('```\\n(a) x (b) y\\n```'),
  cell: render(row, [{text: 'http://h.test/x|y', url: 'http://h.test/x|y'}], url)});""")
		self.assertEqual(out, {"linked": True, "size": 500, "fence": "```\n(a) x (b) y\n```", "cell": '|<a href="http://h.test/x" target="_blank" rel="noopener">http://h.test/x</a>|y|'})

	def test_safety_settings(self):
		"""Raw HTML is not tokenized, and the renderer escapes it and refuses every scheme but http and https."""
		out = self.node("""let used;
win.marked = {Marked: class { use(o) { used = o; } parse(source) {
  const r = used.renderer, self = {parser: {parseInline: () => 'label'}};
  return [r.html.call(self, {text: '<img src=x onerror=a()>'}), r.text.call(self, {text: '<script>', raw: '<script>'}),
    r.link.call(self, {href: 'javascript:a()', raw: '[x](javascript:a())', tokens: []}),
    r.link.call(self, {href: 'data:text/html,x', raw: '[y](data:text/html,x)', tokens: []}),
    r.image.call(self, {href: 'https://h.test/p.png', text: 'pic', raw: ''}),
    r.link.call(self, {href: 'https://h.test/', title: '" onmouseover="a()', raw: '', tokens: []}),
    ['html', 'tag', 'url', 'autolink', 'def'].every(k => used.tokenizer[k]() === undefined)].join('\\n');
} }};
print(vm.runInContext('mdRender', stub)('x', [], r => r).split('\\n'));""")
		self.assertEqual(out[:4], ["&lt;img src=x onerror=a()&gt;", "&lt;script&gt;", "[x](javascript:a())", "[y](data:text/html,x)"])
		self.assertEqual(out[4], '<a href="https://h.test/p.png" target="_blank" rel="noopener">pic</a>')
		self.assertIn('title="&quot; onmouseover=&quot;a()"', out[5])
		self.assertEqual(out[6], "true")

	def test_hostile_texts(self):
		"""With the library: no element or attribute comes from the text."""
		texts = ["<script>alert(1)</script>", "a <img src=x onerror=alert(1)> b", "<pre>\n<script>x</script>", "[a](javascript:alert(1))",
		         "[a](JaVaScRiPt:alert(1))", "[a](data:text/html;base64,AAAA)", "<javascript:alert(1)>", "![p](https://h.test/p.png)",
		         '[a](https://h.test/ "x\\" onmouseover=\\"alert(1)")', "|a|\n|-|\n|<b onclick=x()>y</b>|", "# <iframe src=//h.test>",
		         "`<script>`", "```\"><script>\ncode\n```", "[<img src=x onerror=a()>](https://h.test/)", "&lt;script&gt;",
		         "[r]\n\n[r]: javascript:alert(1)", "[a](vbscript:x) [b](file:///etc/passwd)", "\ue0000\ue001 <svg onload=x()>"]
		for text, html in zip(texts, self.render(*texts)):
			with self.subTest(text=text):
				for name, attributes in re.findall(r"<([a-zA-Z][\w-]*)([^>]*)>", html):
					self.assertIn(name, ("p", "a", "br", "pre", "code", "table", "thead", "tbody", "tr", "th", "td", "h1", "div"), html)
					rest = re.sub(r'\s(href="https://h\.test/[^"]*"|title="[^"]*"|target="_blank"|rel="noopener")', "", attributes)
					self.assertEqual(rest, "", html)

	def test_ampersand_shows_once(self):
		"""Also beside a numeric character reference, which stays as written."""
		cases = ("a & b &#x3c;", "n &#60;script&#62; a & b")
		self.assertEqual(self.render(*cases), ["<p>a &amp; b &amp;#x3c;</p>\n", "<p>n &amp;#60;script&amp;#62; a &amp; b</p>\n"])

	def test_backslash_escapes(self):
		"""An escape shows its character only; marks the page keeps and Windows paths show as written; nothing gets through."""
		cases = {r"a \! b \( \[ \< \# \. c": "a ! b ( [ &lt; # . c", r"\<script> <b>": "&lt;script&gt; &lt;b&gt;", r"\&copy; &copy; &#x3c;": "&amp;copy; &amp;copy; &amp;#x3c;",
		         r"\* \_ \~": r"\* \_ \~", r"C:\Users\.ssh\(x)\*.py": r"C:\Users\.ssh\(x)\*.py", r"(\\host\.share)": r"(\\host\.share)"}
		for (text, shown), html in zip(cases.items(), self.render(*cases)):
			with self.subTest(text=text):
				self.assertEqual(html, "<p>" + shown + "</p>\n")
		table = self.render("| a |\n|---|\n| " + r"C:\x\|y" + " |")[0]	# an escaped pipe after a path stays one cell
		self.assertIn(r"<td>C:\x|y</td>", table)

	def test_marks_and_links(self):
		"""Names, patterns and "~" stay as written; line breaks, choices, tables and the message's links work."""
		literal = "__init__.py a_b_c _x_ test-*.py, kit-* *.py *.md 2*3*4 src/*/a*/ ~50 and ~60"
		parts = [{"text": "see "}, {"text": "a_b.md", "reference": "a_b.md"}, {"text": " "}, {"text": "http://h.test/x_y", "url": "http://h.test/x_y"}]
		table = "|File|N|\n|-|-:|\n|**docs/a_b.md**|7|\n|`docs/c.md`|[D](docs/d.md)|\n(a) yes (b) no"
		links = [{"text": x, "reference": x} for x in ("docs/a_b.md", "docs/c.md")] + [{"text": "D", "reference": "docs/d.md"}]
		plain, linked, cells, lines = self.render(literal, ("see a_b.md http://h.test/x_y", parts), (table, links), "**bold**\nnext\n- one\n(a) x (b) y")
		self.assertEqual(plain, "<p>" + literal + "</p>\n")
		self.assertIn('data-ref="a_b.md" target="_blank" rel="noopener">a_b.md</a>', linked)
		self.assertIn('<a href="http://h.test/x_y" target="_blank" rel="noopener">http://h.test/x_y</a>', linked)
		self.assertEqual(re.findall(r'data-ref="([^"]*)"', cells), ["docs/a_b.md", "docs/c.md", "docs/d.md"])
		self.assertIn('<td align="right">7</td>', cells)
		self.assertIn("<strong><a ", cells)
		self.assertIn("</table>\n<p>(a) yes<br>(b) no</p>", cells)
		self.assertIn("<p><strong>bold</strong><br>next</p>", lines)
		self.assertIn("</ul>\n<p>(a) x<br>(b) y</p>", lines)


class BoldPath(unittest.TestCase):
	"""Bold marks around a file path."""
	def test_path_in_bold_is_linked(self):
		"""The bold marks are not part of the path."""
		source = (KIT / "smk" / "ledger" / "question_paths.py").read_text(encoding="utf-8")
		paths = {"M": SimpleNamespace(PC=None)}	# the module's host object; reading references needs none of it
		exec(compile(source, "question_paths.py", "exec"), paths)
		found = [r[3] for r in paths["references"]("**docs/a.md** and **/*.py** x.md")]
		self.assertEqual(found, ["docs/a.md", "**/*.py**", "x.md"])
		self.assertEqual([r[:2] for r in paths["references"]("**docs/a.md**")], [(2, 11)])	# the marks stay outside the link


if __name__ == "__main__":
	unittest.main()
