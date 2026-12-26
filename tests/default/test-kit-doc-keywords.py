#!/usr/bin/env python3
"""The Keywords line of documents: the rule for one file, `doc-search.py keywords`, the task loop's task and reminder, the
reminder of the after-edit hook."""
import json
import os
import re
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit

kit.kit_loader(kit.kit_path("kit_loader")).install()
from smk.search import doc_keywords as K  # noqa: E402

GOOD = "# T\nKeywords: a, b, c, d, e\n"


def write(root, rel, text):
	"""Write TEXT into ROOT/REL and return the path."""
	path = os.path.join(root, *rel.split("/"))
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)
	return path


class Rule(unittest.TestCase):
	def test_one_file(self):
		root = kit.temp_dir()
		cases = [
			("md", GOOD, None),
			("md", "# T\n\nkeywords: a, b, c\n", None),
			("md", "---\nx: 1\n# no title\n---\n# T\nKeywords: a,b,c\n", None),
			("md", "```\n# in code\n```\n# T\nKeywords: a,b,c\n", None),
			("md", "T\n===\nKeywords: a,b,c\n", None),
			("md", "\ufeff# T\nKeywords: a,b,c\n", None),
			("md", "# T\nbody\nKeywords: a,b,c\n", (1, "no Keywords line under the title")),
			("md", "text\n", (1, "no Keywords line (and no title to put it under)")),
			("md", "", (1, "no Keywords line (and no title to put it under)")),
			("md", "# T\nKeywords: , \n", (2, "empty Keywords line")),
			("md", "# T\nKeywords: a, b\n", (2, "Keywords line has 2 terms; write 5 to 10")),
			("md", "# T\nKeywords: " + ",".join("abcdefghijklmno") + "\n", None),
			("md", "# T\nKeywords: " + ",".join("abcdefghijklmnop") + "\n", (2, "Keywords line has 16 terms; write 5 to 10")),
			("txt", "Keywords: a,b,c\n", None),
			("txt", "Title\nKeywords: a,b,c\n", None),
			("txt", "Title\n\nKeywords: a,b,c\n", (1, "no Keywords line in the first two lines")),
			("txt", "Keywords: a\n", (1, "Keywords line has 1 term; write 5 to 10")),
			("md", "````\n```\n# T\nKeywords: a,b,c\n```\n````\n# Real\n", (7, "no Keywords line under the title")),
			("md", "# " + "x" * (1 << 17) + "\nKeywords: a,b,c\n", (1, "no Keywords line under the title")),
		]
		for i, (kind, text, want) in enumerate(cases):
			with self.subTest(text=text[:60]):
				self.assertEqual(K.problem(write(root, "%d.%s" % (i, kind), text)), want)


def script(p, name):
	"""The script NAME of the kit installed in project P: the home project of a kit is the folder above it."""
	return os.path.join(p.proj, "session-master-kit", name)


def project():
	"""A project with its kit and a second folder; documents good and bad, and some that are left out."""
	p = kit.Project("kw-")
	kit.copy_kit(os.path.join(p.proj, "session-master-kit"))
	other = os.path.join(p.tmp, "other")
	write(p.proj, "docs/good.md", GOOD)
	write(p.proj, "docs/bad.md", "# Bad\n")
	write(p.proj, "docs/notes.txt", "notes\n")
	for left in ("agent-status/s.md", "decisions/d.md", "tasks/open-tasks.md", "handovers/2026/h.md", "guides/archive/a.md", "data.json"):
		write(p.proj, "docs/" + left, "# x\n")
	write(other, "docs/far.md", "# Far\n")
	return p, other


class OnlyFiles(unittest.TestCase):
	"""Documents are regular files below the docs folder, also through a link."""

	@unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "symlink"), "needs pipes and links")
	def test_pipes_and_links(self):
		root = kit.temp_dir()
		docs = os.path.join(root, "docs")
		inside = write(docs, "a.md", "# A\n")
		outside = write(root, "out.md", "# Out\n")
		os.symlink(outside, os.path.join(docs, "out.md"))
		os.symlink(inside, os.path.join(docs, "in.md"))
		pipe = os.path.join(docs, "pipe.md")
		os.mkfifo(pipe)
		self.assertEqual([os.path.basename(p) for p in K.documents(docs, docs, ())], ["a.md", "in.md"])
		held = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)	# a writer with lines: a read of the pipe would not wait here
		self.addCleanup(os.close, held)
		os.write(held, b"x\n" * K.HEAD_LINES)
		with self.assertRaises(OSError):
			K.problem(pipe)


class Templates(unittest.TestCase):
	def test_shipped_documents_and_editor_tasks(self):
		base = os.path.join(kit.kit_dir(), "templates")
		starter = os.path.join(base, "starter")
		for path in K.documents(starter, starter, ()) + [os.path.join(base, "handover-template.md")]:
			with self.subTest(path=path):
				self.assertIsNone(K.problem(path))
		with open(os.path.join(base, "ide", "vscode-tasks.json"), encoding="utf-8") as f:
			tasks = json.load(f)["tasks"]
		line = "docs/a b.md:3: warning: empty Keywords line"
		self.assertEqual(re.match(tasks[0]["problemMatcher"]["pattern"]["regexp"], line).groups(),
		                 ("docs/a b.md", "3", "empty Keywords line"))
		self.assertEqual([t["args"][-1] for t in tasks], ["--changed", "--check", "${file}"])


class Command(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.p, cls.other = project()

	def keywords(self, *args, **kw):
		return self.p.run(script(self.p, "doc-search.py"), "keywords", *args, **kw)

	def test_list_and_check(self):
		code, out, err = self.keywords()
		self.assertEqual((code, out.splitlines()), (0, ["docs/bad.md:1: warning: no Keywords line under the title",
		                                                "docs/notes.txt:1: warning: no Keywords line in the first two lines"]), err)
		self.assertEqual(self.keywords("--check")[0], 1)
		self.assertEqual(self.keywords("--check", "docs/good.md")[:2], (0, ""))

	def test_open_file(self):
		self.assertEqual(self.keywords("--check", "docs/agent-status/s.md", "docs/data.json")[:2], (0, ""))
		self.assertEqual(self.keywords("docs/bad.md")[1].split(":")[0], "docs/bad.md")
		self.assertEqual(self.keywords("docs/missing.md")[0], 2)
		self.assertEqual(self.keywords("--nonsense")[0], 2)

	def test_changed(self):
		old = write(self.p.proj, "docs/old.md", "# Old\n")
		os.utime(old, (time.time() - 3 * 86400,) * 2)
		out = self.keywords("--changed")[1]
		os.unlink(old)
		self.assertIn("docs/bad.md", out)
		self.assertNotIn("old.md", out)


class Registered(unittest.TestCase):
	def test_other_project(self):
		p, other = project()
		write(p.proj, "docs/bad.md", GOOD)
		write(p.proj, "docs/notes.txt", GOOD.replace("# T\n", ""))
		write(p.proj, "session-master-kit/session-master-config.json", json.dumps({"projects": {"far": {"folder": other, "name": "Far"}}}))
		self.assertEqual(p.run(script(p, "doc-search.py"), "keywords", "--check")[:2], (0, ""))
		code, out, err = p.run(script(p, "doc-search.py"), "keywords", "--check", "--project", "all")
		self.assertEqual(code, 1, err)
		self.assertIn(os.path.realpath(other).replace(os.sep, "/") + "/docs/far.md:1: warning:", out)
		self.assertIn("far.md", p.run(script(p, "doc-search.py"), "keywords", os.path.join(other, "docs", "far.md"))[1])
		self.assertEqual(p.run(script(p, "doc-search.py"), "keywords", "--project", "nowhere")[0], 2)


class Ledger:
	"""The five ledger calls the check uses."""

	def __init__(self):
		self.open, self.log, self.n = {}, [], 0

	def t_load(self):
		return "", list(self.open.values()), []

	def t_num(self, e):
		return e["n"]

	def q_field(self, e, name):
		return e["source"]

	def q_title(self, e):
		return e["title"]

	def t_add(self, text, title, source, project=None):
		self.n += 1
		self.open[self.n] = {"n": self.n, "title": title, "text": text, "source": source}
		self.log.append("add")
		return self.n

	def item_event(self, kind, n, event, fields):
		self.open[n].update(fields)
		self.log.append(event)

	def t_done(self, n, text):
		del self.open[n]
		self.log.append("done")


class Loop(unittest.TestCase):
	def setUp(self):
		self.p, _ = project()
		from smk.project.record import Project as Record
		self.record = Record(self.p.proj, kit.kit_dir(), {}, self.p.state)
		os.makedirs(self.p.state, exist_ok=True)
		self.led, self.posts, self.now = Ledger(), [], time.time()

	def step(self, later=0):
		self.now += later
		K.loop_step(self.record, self.p.state, self.led, lambda text, key: self.posts.append(text), self.now)

	def test_one_task_until_none_is_missing(self):
		old = write(self.p.proj, "docs/aaa-old.md", "# Old\n")
		os.utime(old, (self.now - 9 * 86400,) * 2)
		self.step()
		task = self.led.open[1]
		self.assertEqual(task["title"], "Keywords lines: 3 documents")
		self.assertLess(task["text"].index("docs/bad.md"), task["text"].index("docs/aaa-old.md"))	# changed ones first
		self.assertEqual(len(self.posts), 1)
		self.step(3600)	# not due
		write(self.p.proj, "docs/new.md", "# New\n")
		open(os.path.join(self.p.state, K.DIRTY), "w").close()
		self.step(60)
		self.assertEqual((len(self.posts), task["title"]), (2, "Keywords lines: 4 documents"))
		self.assertIn("docs/new.md", self.posts[1])
		self.assertNotIn("docs/bad.md", self.posts[1])
		write(self.p.proj, "docs/new.md", "# New, edited\n")
		open(os.path.join(self.p.state, K.DIRTY), "w").close()
		self.step(60)
		self.assertEqual(len(self.posts), 2)	# same file, same fault
		self.step(86400)
		self.assertEqual(len(self.posts), 3)	# the daily reminder
		for rel in ("aaa-old.md", "bad.md", "new.md"):
			write(self.p.proj, "docs/" + rel, GOOD)
		write(self.p.proj, "docs/notes.txt", "Keywords: a, b, c\n")
		self.step(86400)
		self.assertEqual((self.led.open, len(self.posts), self.led.log), ({}, 3, ["add", "set", "done"]))

	def test_task_names_the_present_documents(self):
		self.step()
		os.rename(os.path.join(self.p.proj, "docs", "bad.md"), os.path.join(self.p.proj, "docs", "other.md"))
		self.step(86400)
		text = self.led.open[1]["text"]
		self.assertIn("docs/other.md", text)
		self.assertNotIn("docs/bad.md", text)

	def test_off_and_a_failed_message(self):
		self.record.config["doc_keywords"] = {"check": False}
		self.step()
		self.assertEqual(self.led.log, [])
		self.record.config["doc_keywords"] = {}

		def fail(text, key):
			raise OSError("no inbox")
		K.loop_step(self.record, self.p.state, self.led, fail, self.now)
		self.step(86400)
		self.assertEqual((len(self.posts), self.led.log), (1, ["add"]))


class MasterLoop(unittest.TestCase):
	def test_tasks_and_messages_in_a_real_ledger(self):
		p, other = project()
		write(p.proj, "session-master-kit/session-master-config.json", json.dumps({"projects": {"far": {"folder": other, "name": "Far"}}}))
		code, out, err = p.run(script(p, "master.py"), "claim", "kw")
		self.assertEqual(code, 0, out + err)
		py = ("import sys; sys.path.insert(0, %r)\nimport kit\nm = kit.load('master', root=%r)\n"
		      "m._submod('maintenance').loop_step()") % (kit.TESTS, p.proj)
		step = write(p.tmp, "step.py", py)

		def loop():
			write(p.state, K.DIRTY, "")
			code, out, err = kit.run_script(step, env=p.env, cwd=p.proj)
			self.assertEqual(code, 0, out + err)
			self.assertNotIn("keywords:", err)
			return p.run(script(p, "master.py"), "t-list")[1]

		listed = loop()
		self.assertIn("Keywords lines: 2 documents", listed)
		self.assertIn("Keywords lines: 1 document", listed.replace("2 documents", ""))
		self.assertIn("without a good line (T1)", p.run(script(p, "master.py"), "inbox")[1])
		write(p.proj, "docs/third.md", "# Third\n")
		self.assertIn("Keywords lines: 3 documents", loop())
		for rel in ("bad.md", "third.md"):
			write(p.proj, "docs/" + rel, GOOD)
		write(p.proj, "docs/notes.txt", "Keywords: a, b, c\n")
		write(other, "docs/far.md", GOOD)
		self.assertNotIn("Keywords lines", loop())


class Hook(unittest.TestCase):
	def test_new_document_once(self):
		p, _ = project()
		path = os.path.join(p.proj, "docs", "bad.md")

		def hook(kind, session="s1", file=path, name="master.py"):
			data = {"hook_event_name": "PostToolUse", "session_id": session, "tool_name": "Write",
			        "tool_input": {"file_path": file}, "tool_response": {"type": kind}}
			args = ("post-hook",) if name == "master.py" else ()
			code, out, err = p.run(script(p, name), *args, stdin=json.dumps(data))
			self.assertEqual(code, 0, err)
			return out

		self.assertNotIn("KEYWORDS", hook("update"))
		self.assertTrue(os.path.exists(os.path.join(p.state, K.DIRTY)), os.listdir(p.state))
		self.assertIn("KEYWORDS: docs/bad.md:1: no Keywords line under the title", hook("create"))
		self.assertNotIn("KEYWORDS", hook("create"))
		self.assertIn("KEYWORDS", hook("create", "s2", name="context-cap-hook.py"))
		self.assertNotIn("KEYWORDS", hook("create", "s3", os.path.join(p.proj, "docs", "good.md")))
		self.assertNotIn("KEYWORDS", hook("create", "s4", os.path.join(p.proj, "docs", "agent-status", "s.md")))
		write(p.proj, "session-master-kit/session-master-config.json", '{"doc_keywords": {"remind": false}}')
		self.assertNotIn("KEYWORDS", hook("create", "s5"))

	def test_editor_tasks_hint(self):
		root = kit.temp_dir()
		self.assertIsNone(K.ide_hint(root, "kit"))
		os.makedirs(os.path.join(root, ".vscode"))
		self.assertIn("copy it to", K.ide_hint(root, "kit"))
		path = write(root, ".vscode/tasks.json", "{}")
		self.assertIn("add the entries", K.ide_hint(root, "kit"))
		with open(path) as f:
			self.assertEqual(f.read(), "{}")
		write(root, ".vscode/tasks.json", "Keywords: open file")
		self.assertIsNone(K.ide_hint(root, "kit"))

	def test_made_by_patch_or_unknown_to_the_last_check(self):
		data = {"tool_name": "apply_patch", "tool_input": {"input": "*** Add File: ./docs/n.md\n+x\n"}}
		self.assertTrue(K._created(data, "/r/docs/n.md", None, "docs/n.md"))
		self.assertFalse(K._created(data, "/r/docs/xn.md", None, "docs/xn.md"))
		write_call = {"tool_name": "Write", "tool_input": {}}
		self.assertTrue(K._created(write_call, "/r/docs/n.md", {}, "docs/n.md"))
		self.assertFalse(K._created(write_call, "/r/docs/n.md", {"docs/n.md": 1}, "docs/n.md"))
		self.assertFalse(K._created(write_call, "/r/docs/n.md", None, "docs/n.md"))


if __name__ == "__main__":
	unittest.main()
