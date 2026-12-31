#!/usr/bin/env python3
"""`master.py gate`: what another person's key can do, and everything it cannot. Made-up projects only; no ssh, no sshd: the gate is
started as sshd would start it, with the call in SSH_ORIGINAL_COMMAND. About a minute and timing dependent, so it is run by hand
before a release; tests/default/test-kit-gate.py is the fast part."""
import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

sys.dont_write_bytecode = True
_BLOB = len(b"ssh-ed25519").to_bytes(4, "big") + b"ssh-ed25519" + (32).to_bytes(4, "big")


def public_key(seed):
	"""A made-up public key line."""
	return "ssh-ed25519 %s someone@example.org\n" % base64.b64encode(_BLOB + bytes([seed]) * 32).decode()


# stores a made-up vector for every indexed text of the given projects; prints their keys by project and file
EMBED = """import json, runpy, sqlite3, sys, time
runpy.run_path(sys.argv[1])['_kit_loader']().install()
from smk.search import helper_llm as h
tag, out = 'made-up:latest@0123abcd', {}
for root in sys.argv[4:]:
	files = out.setdefault(root.rsplit('/', 1)[-1], {})
	texts = []
	for name, sql, shape in (('docs', 'select path, heading, text from chunks', h.doc_chunk_text),
	                         ('code', "select path, kind, owner, name, sig, doc from sym where kind != 'ref'", h.code_symbol_text)):
		for path, *row in sqlite3.connect(root + '/.smk/db/%s.sqlite' % name).execute(sql):
			texts.append(shape(*row))
			files.setdefault(path, []).append(h._key(tag, texts[-1]))
	h.cached_embeddings({'embed_model': tag, 'embed_db': sys.argv[2]}, sys.argv[3], texts, time.monotonic() + 60,
	                    embed_fn=lambda _, part, timeout=None: [[(hash(t) >> i) % 200 - 99.5 for i in range(24)] for t in part])
print(json.dumps(out))
"""


@unittest.skipIf(os.name == "nt", "the gate is for sshd of a POSIX system")
class Gate(unittest.TestCase):
	"""A home with a shared project, a private one and one which is not shared, all indexed."""

	@classmethod
	def setUpClass(cls):
		temp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(temp.cleanup)
		cls.base = Path(temp.name).resolve()
		cls.home = cls.base / "home"
		cls.roots = {key: cls.base / key for key in ("extra", "secret", "other")}
		cls.state = cls.base / "state"
		cls.kit = cls.home / "session-master-kit"
		for folder in (cls.home, cls.state, *cls.roots.values()):
			folder.mkdir()
		tkit.copy_kit(str(cls.kit))
		cls.env = {k: v for k, v in os.environ.items() if not k.startswith(("SESSION_MASTER", "SMK_", "CLAUDE", "CODEX", "MASTER_", "CODE_SEARCH"))}
		cls.env.update(SESSION_MASTER_SERVER="off", HOME=str(cls.base))
		cls.settings()
		words = {"extra": "violet", "secret": "crimson", "other": "saffron"}
		for key, word in words.items():
			root = cls.roots[key]
			cls.write(root / "docs" / "guide.md", "# %s guide\n\n## Setup\n\n%s zebra notes. Mail someone@example.org, file /Users/someone/hidden/plan.txt\n\nssh key sk-abcdefghij0123456789abcd\n" % (word, word))
			cls.write(root / "app.py", "class Engine:\n\tdef %s_zebra(self):\n\t\t\"\"\"Zebra of %s.\"\"\"\n\ndef caller():\n\tEngine().%s_zebra()\n" % (word, word, word))
		extra = cls.roots["extra"]
		cls.write(cls.base / "outside.md", "# Outside\n\nquokka outside the project\n")
		cls.write(cls.base / "outside.py", "def quokka_outside():\n\tpass\n")
		for name in ("docs/tasks/open-questions.md", "docs/agent-status/job.md", "docs/handover.md", "docs/memory/note.md", "docs/logs/run.md", "docs/decisions/d.md", "docs/task-outcomes/t.md"):
			cls.write(extra / name, "# Record\n\nquokka record %s\n" % name)
		cls.write(extra / "inbox.py", "def wombat_code():\n\tpass\n")
		# a record folder of the settings, written there in other letter case
		cls.write(extra / "docs" / "ownrec" / "choice.md", "# Choice\n\nquokka own record\n")
		cls.write(extra / ".private" / "note.md", "# Note\n\nquokka hidden\n")
		if hasattr(os, "symlink"):
			os.symlink(cls.base / "outside.md", extra / "docs" / "linked.md")
			os.symlink(cls.base / "outside.py", extra / "linked.py")
		for key in ("extra", "secret", "other"):
			for script in ("doc-search.py", "code-search.py"):
				cls.run_kit(script, "index", "--project", key, "--root", str(cls.roots[key]))
		cls.run_kit("master.py", "t-add", "--project", "extra", "--title", "Violet task", "see /Users/someone/x.txt")
		cls.run_kit("master.py", "t-add", "--project", "secret", "--title", "Crimson task", "crimson")
		cls.run_kit("master.py", "q-add", "--project", "extra", "--topic", "gate", "--new-topic", "--title", "Violet question", "violetquestiontext")
		cls.run_kit("master.py", "q-add", "--project", "secret", "--topic", "gate", "--title", "Crimson question", "crimsonquestiontext")
		for seed, (name, projects, more) in enumerate((("reader", "extra", []), ("dated", "extra", ["--since", "2000-01-01"]),
		                                               ("later", "extra", ["--since", "2999-01-01"]), ("two", "extra,other", []),
		                                               ("off2", "extra", []), ("gone", "extra", [])), 1):
			key = cls.base / (name + ".pub")
			cls.write(key, public_key(seed))
			cls.added = cls.run_kit("master.py", "person-add", name, "--role", "reader", "--project", projects, "--key-file", str(key), *more)

	@classmethod
	def settings(cls, private=(), leave_out=None):
		projects = {key: {"folder": str(root)} for key, root in cls.roots.items()}
		projects["extra"]["folders"] = {"agent-status": "docs/OwnRec"}
		if leave_out is not None:
			projects["extra"]["gate_leave_out"] = leave_out
		for key in ("secret", *private):
			projects[key]["private"] = True
		store = {"embed_db": str(cls.base / "store.sqlite")}
		cls.write(cls.kit / "session-master.json", json.dumps({"state_dir": str(cls.state), "helper_llm": store, "projects": projects}))

	@staticmethod
	def write(path, text):
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")

	@classmethod
	def run_kit(cls, script, *args, ok=True, env=None):
		found = subprocess.run([sys.executable, "-I", str(cls.kit / script), *args], capture_output=True, text=True, env=env or cls.env,
		                       cwd=str(cls.home), timeout=600)
		if ok and found.returncode:
			raise AssertionError("%s %s: %s%s" % (script, args, found.stdout, found.stderr))
		return found.stdout if ok else (found.returncode, found.stdout + found.stderr)

	def setUp(self):
		for path in (self.state / "gate").glob("rate-*"):
			path.unlink()

	def call(self, command, person="reader", env=None, argv=None):
		"""(exit code, stdout bytes, stderr text) of one call as sshd makes it."""
		env = dict(self.env, **(env or {}))
		if command is not None:
			env["SSH_ORIGINAL_COMMAND"] = command
		found = subprocess.run([sys.executable, "-I", str(self.kit / "master.py"), "gate", *(argv or ["--person", person])], capture_output=True,
		                       env=env, cwd=str(self.base), timeout=600)
		return found.returncode, found.stdout, found.stderr.decode("utf-8", "replace")

	def answered(self, command, person="reader"):
		code, out, err = self.call(command, person)
		self.assertEqual((code, err), (0, ""), command)
		return out.decode()

	def refused(self, command, words="", person="reader", **more):
		code, out, err = self.call(command, person, **more)
		self.assertEqual((code, out), (1, b""), "%r was answered: %r" % (command, out[:300]))
		self.assertEqual(err.count("\n"), 1, err)
		self.assertTrue(err.startswith("refused: ") and words in err, err)
		self.assertNotIn(str(self.base), err)
		self.assertNotIn("Traceback", err)
		return err

	def clean(self, text):
		for word in ("crimson", "saffron", "quokka", str(self.base), "/Users/someone", "someone@example.org", "sk-abcdefghij"):
			self.assertNotIn(word, text)

	def test_searches_answer_and_mask(self):
		for command in ('doc-search q "zebra"', "doc-search section docs/guide.md Setup", 'code-search q "engine"', "code-search def violet_zebra",
		                "code-search def Engine.violet_zebra", "code-search outline app.py", "code-search outline Engine", "code-search callers violet_zebra"):
			text = self.answered(command)
			self.assertTrue("violet" in text or "app.py:" in text, "%s: %s" % (command, text))
			self.clean(text)
		self.assertIn("[email]", self.answered('doc-search q "zebra" -k 1 --project extra'))
		self.assertIn("commands", self.answered("help"))
		self.assertIn("projects: extra;", self.answered("whoami"))

	def test_links_and_records_are_not_shown(self):
		for command in ('doc-search q "quokka" -k 20', 'code-search q "quokka outside"', "code-search def quokka_outside",
		                "code-search outline linked.py", "doc-search section docs/linked.md Outside", "doc-search section docs/handover.md Record",
		                "doc-search section docs/tasks/open-questions.md Record", 'doc-search q "violetquestiontext"'):
			self.assertEqual(self.answered(command), "no match\n", command)

	def test_code_with_the_name_of_a_record_is_shown(self):
		self.assertIn("inbox.py:1", self.answered("code-search def wombat_code"))

	def test_only_the_fixed_commands(self):
		for command in ("ls", "bash -i", "sh -c id", "scp -t x", "help; id", "help && id", "help | sh", "help $(id)", "help `id`", "help > f",
		                "code-search def x;id", "doc-search q zebra ; rm -rf .", "code-search index", "doc-search index", "vectors import f",
		                "doc-search vectors export extra f", "query", "master.py t-add x", "gate --person dated", "person-off dated",
		                "DOC=1 help", "SESSION_MASTER_DIR=/tmp whoami", "code-search", "doc-search toc docs/guide.md", "Help", "hel"):
			self.refused(command)

	def test_options(self):
		for command in ("doc-search q zebra --project extra --project extra", "doc-search q zebra --proj extra", "doc-search q zebra --project=extra",
		                "doc-search q zebra --root /", "doc-search q zebra --db /etc/passwd", "doc-search q zebra -k 0", "doc-search q zebra -k 1000",
		                "doc-search q zebra -k 1 -k 2", "code-search def violet_zebra -k 1", "help --project extra", "vectors export /tmp/x",
		                "vectors export --output x", "code-search callers violet_zebra -n 9", "doc-search q --cap", "query --json 'select 1'"):
			self.refused(command)

	def test_paths(self):
		for path in ("../outside.py", "docs/../../outside.md", "/etc/passwd", "~/x", "docs/.hidden", "docs//guide.md", "C:\\x"):
			self.refused("code-search outline %s" % shlex.quote(path), "not a file")
			self.refused("doc-search section %s Setup" % shlex.quote(path), "not a file")

	def test_strange_input(self):
		self.refused("help\nid", "control characters")
		self.refused("help\r", "control characters")
		self.refused("doc-search q 'a\u202eb'", "control characters")
		self.refused("doc-search q 'unbalanced", "quotes")
		self.refused("doc-search q " + "a" * 5000, "longer")
		self.refused("h\u0435lp", "unknown command")	# a Cyrillic e
		self.refused("code-search def violet_z\u0435bra", "not a name")
		self.refused("doc-search q zebra --pro\u0458ect extra", "option")
		self.refused("doc-search q zebra --project extr\u0430", "unknown project")
		self.refused("", "no command")
		self.refused(None, "no command")
		self.refused("help", "no access", argv=["--person", "reader", "extra"])
		self.refused("help", "no access", argv=["--person", "../reader"])
		self.refused("help", "no access", person="nobody")

	def test_environment_of_the_caller_changes_nothing(self):
		code, out, _ = self.call("whoami", env={"SESSION_MASTER_DIR": str(self.base / "elsewhere"), "SESSION_MASTER_PROJECT_ID": "secret"})
		self.assertEqual(code, 0)
		self.assertIn(b"projects: extra;", out)

	def test_one_answer_for_unknown_private_and_not_shared(self):
		answers = {self.refused("doc-search q zebra --project " + key) for key in ("secret", "other", "home", "nothing", "all", "../secret")}
		self.assertEqual(answers, {"refused: unknown project\n"})
		for command in ("query 'select * from v_tasks' --project secret", "vectors export --project secret", "code-search def crimson_zebra --project secret"):
			self.refused(command, "unknown project")
		self.refused("doc-search q zebra", "--project", person="two")
		self.assertIn("saffron", self.answered("doc-search q zebra --project other", "two"))

	def test_private_after_person_add(self):
		self.addCleanup(self.settings)
		self.settings(private=["extra"])
		self.refused("doc-search q zebra", "unknown project")
		self.refused("query 'select * from v_tasks'", "unknown project")
		self.assertIn("projects: none", self.answered("whoami"))
		self.assertIn("saffron", self.answered("doc-search q zebra", "two"))

	def test_broken_settings_close_the_gate(self):
		self.addCleanup(self.settings)
		self.write(self.kit / "session-master.json", '{"projects": ')
		self.refused("help")

	def test_query(self):
		rows = json.loads(self.answered("query 'select project, title from v_tasks'"))["rows"]
		self.assertEqual(rows, [["extra", "Violet task"]])
		for view in ("v_about", "v_tasks", "v_questions", "v_question_texts", "v_task_links", "v_tokens", "v_runs", "v_findings"):
			self.clean(self.answered("query 'select * from %s'" % view))
		self.assertIn("v_tasks", self.answered("query --views"))
		self.assertEqual(json.loads(self.answered("query 'select revision from v_about'"))["rows"], [[0]])
		self.assertEqual(json.loads(self.answered("query 'with a as (select number from v_tasks) select count(*) from a;'"))["rows"], [[1]])

	def test_question_texts_from_the_start_date_only(self):
		texts = "query 'select text from v_question_texts'"
		titles = "query 'select title from v_questions'"
		for person, text, title in (("reader", [], [[None]]), ("later", [], [[None]]), ("dated", [["violetquestiontext"]], [["Violet question"]])):
			self.assertEqual(json.loads(self.answered(texts, person))["rows"], text, person)
			self.assertEqual(json.loads(self.answered(titles, person))["rows"], title, person)

	def test_sql_attacks(self):
		for sql in ("select * from sqlite_master", "select sql from sqlite_schema", "select * from sqlite_temp_master",
		            "select * from pragma_database_list", "attach database 'x' as y", "with a as (select 1) delete from v_tasks",
		            "select 1; select 2", "select 1; attach 'x' as y", "pragma table_info(v_tasks)", "drop table v_tasks",
		            "select load_extension('x')", "select readfile('/etc/passwd')", "select * from dbstat", "select * from other_view",
		            "with recursive a(x) as (select 1 union all select x+1 from a) select count(*) from a"):
			self.refused("query " + shlex.quote(sql))

	def test_person_off_at_once(self):
		self.answered("whoami", "gone")
		self.run_kit("master.py", "person-off", "gone")
		self.refused("whoami", "no access", person="gone")
		self.assertIn("| off", self.run_kit("master.py", "person-list"))
		code, text = self.run_kit("master.py", "person-add", "gone", "--role", "reader", "--project", "extra", "--key-file", str(self.base / "gone.pub"), ok=False)
		self.assertTrue(code and "used before" in text, text)

	def test_person_add(self):
		self.assertIn('restrict,command="', self.added)
		line = self.added.strip().splitlines()[-1]
		command = shlex.split(line[len('restrict,command="'):line.index('" ssh-ed25519')])
		self.assertEqual(command[1:], ["-I", str(self.kit / "master.py"), "gate", "--person", "gone"])
		self.assertTrue(os.path.isabs(command[0]))
		self.assertNotIn("someone@", line)
		self.assertFalse((self.base / ".ssh").exists())
		two = self.base / "two-keys.pub"
		self.write(two, public_key(40) + public_key(41))
		private = self.base / "private"
		self.write(private, "-----BEGIN OPENSSH PRIVATE KEY-----\n")
		option = self.base / "option.pub"
		self.write(option, 'command="x" ' + public_key(42))
		good = self.base / "good.pub"
		self.write(good, public_key(43))
		for args, words in ((["x1", "--role", "developer", "--project", "extra", "--key-file", str(good)], "not built yet"),
		                    (["x1", "--role", "reader", "--project", "secret", "--key-file", str(good)], "private"),
		                    (["x1", "--role", "reader", "--project", "extra,none", "--key-file", str(good)], "not a registered"),
		                    (["X 1", "--role", "reader", "--project", "extra", "--key-file", str(good)], "a name is"),
		                    (["x1", "--role", "reader", "--project", "extra", "--key-file", str(two)], "one public key"),
		                    (["x1", "--role", "reader", "--project", "extra", "--key-file", str(private)], "private key"),
		                    (["x1", "--role", "reader", "--project", "extra", "--key-file", str(option)], "without options"),
		                    (["x1", "--role", "reader", "--project", "extra", "--key-file", str(self.base / "reader.pub")], "already has this key"),
		                    (["x1", "--role", "reader", "--project", "extra", "--key-file", str(good), "--since", "soon"], "date")):
			code, text = self.run_kit("master.py", "person-add", *args, ok=False)
			self.assertTrue(code and words in text, "%s: %s" % (args, text))
		code, text = self.run_kit("master.py", "person-add", "x2", "--role", "reader", "--project", "extra", "--key-file", str(good), ok=False,
		                          env=dict(self.env, SMK_AGENT_JOB="job"))
		self.assertTrue(code and "only the master" in text, text)

	def test_calls_per_minute_and_at_once(self):
		rate = self.state / "gate" / "rate-reader.json"
		self.write(rate, json.dumps([time.time()] * 30))
		self.refused("help", "in a minute")
		self.write(rate, json.dumps([time.time() - 90] * 30))
		self.answered("help")
		holder = subprocess.Popen([sys.executable, "-I", "-c", "import runpy,sys\nm=runpy.run_path(sys.argv[1])\nm['_kit_loader']().install()\n"
		                           "from smk.base import platform_compat as PC\nwith PC.state_files().locked(sys.argv[2], 5, record=False):\n\tprint(1, flush=True)\n\tsys.stdin.read()",
		                           str(self.kit / "master.py"), str(self.state / "gate" / "call-reader")], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
		try:
			self.assertEqual(holder.stdout.readline().strip(), b"1")
			self.refused("help", "still running")
			self.answered("help", "dated")
		finally:
			holder.communicate(timeout=150)

	def test_vectors_export_of_the_shared_project_only(self):
		store = self.base / "store.sqlite"
		self.addCleanup(lambda: store.unlink(missing_ok=True))
		script = self.base / "embed.py"
		self.write(script, EMBED)
		made = subprocess.run([sys.executable, "-I", str(script), str(self.kit / "master.py"), str(store), str(self.state),
		                       *(str(self.roots[key]) for key in ("extra", "secret", "other"))], capture_output=True, text=True, env=self.env, timeout=600)
		self.assertEqual(made.returncode, 0, made.stderr)
		keys = json.loads(made.stdout)	# {project: {file: [key]}}
		code, data, err = self.call("vectors export")
		self.assertEqual((code, err), (0, ""))
		self.assertEqual(data[:9], b"SMKVEC01\n")
		given = {key for files in keys["extra"].values() for key in files if bytes.fromhex(key) in data}
		shown = {key for name, found in keys["extra"].items() if name in ("docs/guide.md", "app.py", "inbox.py") for key in found}
		self.assertEqual(given, shown)
		hidden = {key for project in ("secret", "other") for found in keys[project].values() for key in found} - shown
		hidden |= {key for name, found in keys["extra"].items() if name not in ("docs/guide.md", "app.py", "inbox.py") for key in found}
		self.assertTrue(hidden)
		self.assertFalse([key for key in hidden - shown if bytes.fromhex(key) in data])

	def test_nothing_else_is_written(self):
		def files():
			return {str(p.relative_to(self.base)): p.stat().st_mtime_ns for p in self.base.rglob("*") if p.is_file()
			        and not str(p.relative_to(self.base)).startswith(("state/gate/", "state/query/")) and not p.name.endswith(("-shm", "-wal"))}
		self.answered("whoami")
		before = files()
		for command in ('doc-search q "zebra"', "code-search def violet_zebra", "query 'select * from v_tasks'", "query --views", "help", "rm x"):
			self.call(command)
		after = files()
		self.assertEqual(sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k)), [])
		self.assertFalse((self.state / "server.json").exists())

	def test_log(self):
		log = self.state / "gate" / "log.jsonl"
		self.answered('doc-search q "zebra"')
		self.refused("doc-search q " + "b" * 1000 + " extra")
		rows = [json.loads(line) for line in log.read_text().splitlines()]
		self.assertEqual((rows[-2]["person"], rows[-2]["command"], rows[-2]["project"], rows[-2]["refused"]), ("reader", "doc-search q", "extra", ""))
		self.assertTrue(rows[-2]["rows"] and rows[-2]["bytes"] and rows[-1]["refused"])
		shown = self.run_kit("master.py", "gate-log", "--person", "reader")
		self.assertIn("doc-search q", shown)
		self.assertNotIn("| dated |", shown)

	def test_vectors_export_without_vectors_and_the_indexes_stay(self):
		before = {str(p): p.read_bytes() for p in self.state.rglob("*.sqlite") if p.name in ("docs.sqlite", "code.sqlite")}
		self.write(self.roots["extra"] / "docs" / "new.md", "# New\n\nwombat\n")
		self.addCleanup((self.roots["extra"] / "docs" / "new.md").unlink)
		self.assertEqual(self.answered('doc-search q "wombat"'), "no match\n")
		self.refused("vectors export", "no vectors")
		self.assertEqual(before, {path: Path(path).read_bytes() for path in before})
		self.assertEqual(list((self.state / "gate").glob("export-*")), [])

	# --- files: what a hit may come from ---

	SEARCHES = ('doc-search q "zebra"', "doc-search section docs/guide.md Setup", 'code-search q "engine"', "code-search def violet_zebra",
	            "code-search outline app.py", "code-search outline Engine", "code-search callers violet_zebra")

	def change(self, path, text):
		"""Write TEXT to PATH until the end of the test."""
		old = path.read_bytes()
		self.addCleanup(path.write_bytes, old)
		path.write_bytes(text)

	def silent(self, *names):
		"""No search gives a hit of the files NAMES."""
		for command in self.SEARCHES:
			text = self.answered(command)
			for name in names:
				self.assertNotIn(name, text, command)

	def vectors(self):
		"""(names of the files of the project extra whose vectors are exported)."""
		store = self.base / "store.sqlite"
		self.addCleanup(lambda: store.unlink(missing_ok=True))
		script = self.base / "embed.py"
		self.write(script, EMBED)
		made = subprocess.run([sys.executable, "-I", str(script), str(self.kit / "master.py"), str(store), str(self.state), str(self.roots["extra"])],
		                      capture_output=True, text=True, env=self.env, timeout=600)
		self.assertEqual(made.returncode, 0, made.stderr)
		code, data, _ = self.call("vectors export")
		if code:
			return set()
		return {name for name, keys in json.loads(made.stdout)["extra"].items() if any(bytes.fromhex(key) in data for key in keys)}

	def test_a_changed_file_gives_no_old_text(self):
		guide, app = self.roots["extra"] / "docs" / "guide.md", self.roots["extra"] / "app.py"
		for path in (guide, app):	# the same size: only the content tells
			self.change(path, path.read_bytes().replace(b"violet", b"indigo"))
		self.silent("docs/guide.md", "app.py", "violet", "indigo")
		self.assertEqual(self.vectors() & {"docs/guide.md", "app.py"}, set())

	def test_a_file_with_two_links_is_left_out(self):
		for name in ("docs/guide.md", "app.py"):
			other = self.base / ("twin-" + os.path.basename(name))
			os.link(self.roots["extra"] / name, other)
			self.addCleanup(other.unlink)
		self.silent("docs/guide.md", "app.py", "violet")
		self.assertEqual(self.vectors() & {"docs/guide.md", "app.py"}, set())

	def test_a_file_which_became_a_link_is_left_out(self):
		app = self.roots["extra"] / "app.py"
		twin = self.base / "same-app.py"
		twin.write_bytes(app.read_bytes())
		old = app.read_bytes()
		app.unlink()
		os.symlink(twin, app)
		self.addCleanup(lambda: (app.unlink(), app.write_bytes(old), twin.unlink()))
		self.silent("app.py:")

	def test_files_left_out_by_the_owner(self):
		self.addCleanup(self.settings)
		for entries, gone, kept in ((["docs/guide.md"], ["docs/guide.md"], ["app.py"]), (["docs/"], ["docs/guide.md"], ["app.py"]),
		                            (["*.PY"], ["app.py"], ["docs/guide.md"]), ("docs/guide.md", ["docs/guide.md", "app.py"], [])):
			self.settings(leave_out=entries)
			self.setUp()	# the calls per minute
			self.silent(*gone)
			given = self.vectors()
			self.assertEqual(given & set(gone), set(), entries)
			self.assertTrue(set(kept) <= given, (entries, given))
			for name in kept:
				self.assertTrue(any(name in self.answered(command) for command in self.SEARCHES), (entries, name))

	# --- the boundaries of one call ---

	def rows(self):
		return [json.loads(line) for line in (self.state / "gate" / "log.jsonl").read_text().splitlines()]

	def test_the_log_keeps_no_text_of_the_caller(self):
		log = self.state / "gate" / "log.jsonl"
		log.unlink(missing_ok=True)
		for command in ('doc-search q "walrusphrase"', "query 'select walruscolumn from v_tasks'", "doc-search q zebra --project walrusproject",
		                "code-search def walrusname", "walruscommand", "code-search outline ../walrusfile", "help 'walrus"):
			self.call(command)
		self.assertNotIn("walrus", log.read_text())
		self.assertNotIn("walrus", self.run_kit("master.py", "gate-log"))
		self.assertEqual([row["refused"] for row in self.rows()],
		                 ["", "query", "unknown-project", "", "unknown-command", "bad-value", "bad-quotes"])
		self.assertEqual({tuple(sorted(row)) for row in self.rows()},
		                 {("bytes", "command", "ms", "person", "project", "refused", "rows", "time")})

	def test_another_project_and_a_path_outside_stay_closed(self):
		for command in ('doc-search q "saffron crimson quokka" -k 20', 'code-search q "saffron zebra"', "code-search def saffron_zebra",
		                "code-search callers crimson_zebra", "code-search def quokka_outside"):
			self.clean(self.answered(command))
		for key in ("other", "secret"):
			for path in (str(self.roots[key] / "app.py"), "../%s/app.py" % key, str(self.base / "outside.py")):
				self.refused("code-search outline %s" % shlex.quote(path), "not a file")
			self.assertEqual(self.answered("code-search outline %s/app.py" % key), "no match\n")
		self.assertEqual(json.loads(self.answered("query \"select title from v_tasks where project != 'extra'\""))["rows"], [])

	def test_hidden_and_record_folders_stay_closed(self):
		for command in ('doc-search q "quokka own record" -k 20', "doc-search section docs/ownrec/choice.md Choice",
		                "doc-search section .private/note.md Note"):
			code, out, _ = self.call(command)
			self.assertNotIn(b"quokka", out, command)

	def test_quoting_and_options_in_place_of_values(self):
		for command in ("'help; id'", "'code-search q' zebra", "code-search 'q zebra'", '"doc-search" "q" "zebra" "--project" "-k"',
		                "doc-search q zebra --project", "doc-search q zebra -k", "doc-search q zebra -k --project", "doc-search q zebra --project -k",
		                "doc-search q --project extra", "code-search def --project extra", "code-search def -- violet_zebra", "doc-search q -- -x",
		                "query --views --views", "query --views 'select 1'", "help ''", "doc-search q ''", "doc-search q zebra ''", "'' help", "\\"):
			self.refused(command)
		for command in ("he''lp", 'who\\ami', "doc-search q $HOME", "doc-search q '*'", "doc-search q 'a\" OR \"b'", "code-search q 'NEAR( * ^ :'"):
			code, out, err = self.call(command)
			self.assertEqual((code, err), (0, ""), command)
			self.clean(out.decode())

	def test_a_very_long_input(self):
		for command in ("help " + "a " * 50000, "doc-search q " + "a" * 100000, "query " + "(" * 50000, " " * 100000 + "help"):
			start = time.monotonic()
			self.refused(command, "longer")
			self.assertLess(time.monotonic() - start, 150)
		self.assertLess((self.state / "gate" / "log.jsonl").stat().st_size, 100000)
		code, _, err = self.call("doc-search q " + "a" * 3900)
		self.assertEqual((code, err), (0, ""))

	def test_a_line_break_makes_one_log_line(self):
		log = self.state / "gate" / "log.jsonl"
		for command in ("help\nid", "doc-search q 'a\nb'", "doc-search q zebra --project 'x\r\n{\"person\": \"dated\"}'", "help\u2028id"):
			before = len(log.read_bytes().splitlines()) if log.exists() else 0
			self.refused(command, "line breaks")
			self.assertEqual(len(log.read_bytes().splitlines()), before + 1, command)
			self.assertEqual(self.rows()[-1]["person"], "reader")

	@staticmethod
	def joined(times, what):
		"""A query of 2 to the power TIMES rows."""
		return "select %s from %s" % (what, ", ".join("(select 1 union all select 2) t%d" % n for n in range(times)))

	@property
	def endless(self):
		return "query " + shlex.quote(self.joined(40, "count(*)"))

	def test_endless_and_huge_queries_end(self):
		for sql, words in ((self.joined(40, "count(*)"), "stopped after"),
		                   ("with recursive a(x) as (select 1 union all select x+1 from a) select count(*) from a", "only be read"),
		                   ("select length(zeroblob(1000000000))", "too big"),
		                   (self.joined(20, "1"), "rows"),
		                   (self.joined(7, "hex(zeroblob(100000))"), "larger than")):
			start = time.monotonic()
			self.refused("query " + shlex.quote(sql), words)
			self.assertLess(time.monotonic() - start, 300, sql)

	def test_the_run_time_of_a_call_is_limited(self):
		serve = self.kit / "smk" / "gate" / "serve.py"
		self.change(serve, serve.read_bytes().replace(b"\nSECONDS = 60", b"\nSECONDS = 2"))
		start = time.monotonic()
		self.refused(self.endless, "longer than 2 seconds")
		self.assertLess(time.monotonic() - start, 150)
		self.assertEqual(self.rows()[-1]["refused"], "time")

	def test_many_calls_at_once_and_the_master_still_answers(self):
		env = dict(self.env, SSH_ORIGINAL_COMMAND=self.endless)
		calls = [subprocess.Popen([sys.executable, "-I", str(self.kit / "master.py"), "gate", "--person", person], stdout=subprocess.PIPE,
		                          stderr=subprocess.PIPE, env=env, cwd=str(self.base)) for person in ["reader"] * 12 + ["dated", "later"]]
		try:
			start = time.monotonic()
			self.assertIn("Violet task", self.run_kit("master.py", "query", "select title from v_tasks"))
			self.run_kit("master.py", "t-list")
			self.assertLess(time.monotonic() - start, 300)
		finally:
			ends = [(call.communicate(timeout=600), call.returncode) for call in calls]
		for (out, err), code in ends:
			self.assertEqual((code, out), (1, b""), err)
			self.assertTrue(b"still running" in err or b"stopped after" in err or b"in a minute" in err, err)

	# --- a caller who does not read, memory, the log, programs ---

	def serve_change(self, old, new, name="serve.py"):
		source = self.kit / "smk" / "gate" / name
		found = source.read_bytes()
		self.assertIn(old, found)
		self.change(source, found.replace(old, new))

	def stalled(self, person="reader"):
		"""A call whose answer is larger than a pipe, with nobody reading it."""
		env = dict(self.env, SSH_ORIGINAL_COMMAND='query "select hex(zeroblob(400000))"')
		call = subprocess.Popen([sys.executable, "-I", str(self.kit / "master.py"), "gate", "--person", person], stdout=subprocess.PIPE,
		                        stderr=subprocess.PIPE, env=env, cwd=str(self.base))

		def end():
			call.kill()
			call.communicate()
		self.addCleanup(end)
		return call

	def logged(self, person, seconds=30):
		"""Wait until the log has a row of PERSON."""
		log = self.state / "gate" / "log.jsonl"
		end = time.monotonic() + seconds
		while not (log.exists() and any(row["person"] == person for row in self.rows())):
			self.assertLess(time.monotonic(), end, "no log row")
			time.sleep(0.1)

	def fresh_log(self):
		for name in ("log.jsonl", "log.jsonl.1", "refused.json"):
			(self.state / "gate" / name).unlink(missing_ok=True)

	def test_a_reader_who_does_not_read_is_ended_by_the_time_limit(self):
		self.serve_change(b"\nSECONDS = 60", b"\nSECONDS = 4")
		self.fresh_log()
		call = self.stalled()
		self.logged("reader")
		self.refused("help", "still running")	# one call at a time, also while the answer is written
		self.assertEqual(call.wait(timeout=100), 1)
		self.assertIn("time", [row["refused"] for row in self.rows()])

	def test_person_off_ends_a_running_call(self):
		self.fresh_log()
		call = self.stalled("off2")
		self.logged("off2")
		self.assertIsNone(call.poll())
		self.run_kit("master.py", "person-off", "off2")
		self.assertEqual(call.wait(timeout=100), 1)
		self.assertEqual(self.rows()[-1]["refused"], "no-access")

	def test_an_ended_export_leaves_no_folder(self):
		self.serve_change(b"\nEXPORT_SECONDS = 300", b"\nEXPORT_SECONDS = 3")
		self.serve_change(b"done = vector_share.export(", b"time.sleep(30); done = vector_share.export(")
		self.refused("vectors export", "longer than 3 seconds")
		self.assertEqual(list((self.state / "gate").glob("export-*")), [])

	def test_memory_and_temporary_files_of_a_query_are_capped(self):
		ten = "(values(1),(2),(3),(4),(5),(6),(7),(8),(9),(10))"
		many = lambda n: ", ".join("%s t%d" % (ten, i) for i in range(n))
		for sql, words in (("select " + ", ".join(["hex(zeroblob(2400000))"] * 20), "too big"),
		                   ("select " + ", ".join(["1"] * 65), "too many columns"),
		                   ("select count(distinct randomblob(900000)) from " + many(4), "memory"),
		                   ("select length(x) from (select zeroblob(900000) x, random() r from %s order by r limit 1000000) order by x" % many(3), "memory")):
			self.refused("query " + shlex.quote(sql), words)

	def test_one_log_row_per_person_reason_and_minute(self):
		self.fresh_log()
		counts = self.state / "gate" / "refused.json"
		for _ in range(3):
			time.sleep(max(0, 3 - (60 - time.time() % 60)))	# not over the change of the minute
			self.fresh_log()
			for _ in range(5):
				self.refused("help", "no access", person="nobody")
			if len(self.rows()) == 1:
				break
		self.assertEqual([(row["person"], row["refused"]) for row in self.rows()], [("nobody", "no-access")])
		self.assertIn("+4 more", self.run_kit("master.py", "gate-log", "--person", "nobody"))
		found = json.loads(counts.read_text())
		found["nobody no-access"][0] = "2000-01-01 00:00"
		counts.write_text(json.dumps(found))
		self.refused("help", "no access", person="nobody")
		self.assertEqual([row.get("more") for row in self.rows()], [None, 4])
		self.assertIn("+4 more", self.run_kit("master.py", "gate-log"))

	def test_the_log_is_written_under_a_lock(self):
		self.fresh_log()
		holder = subprocess.Popen([sys.executable, "-I", "-c", "import runpy,sys\nm=runpy.run_path(sys.argv[1])\nm['_kit_loader']().install()\n"
		                           "from smk.base import platform_compat as PC\nwith PC.state_files().locked(sys.argv[2], 5, record=False):\n\tprint(1, flush=True)\n\tsys.stdin.read()",
		                           str(self.kit / "master.py"), str(self.state / "gate" / "log")], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
		try:
			self.assertEqual(holder.stdout.readline().strip(), b"1")
			env = dict(self.env, SSH_ORIGINAL_COMMAND="help")
			call = subprocess.Popen([sys.executable, "-I", str(self.kit / "master.py"), "gate", "--person", "reader"], stdout=subprocess.PIPE,
			                        stderr=subprocess.PIPE, env=env, cwd=str(self.base))
			time.sleep(2)
			self.assertIsNone(call.poll(), "answered without waiting for the log")
		finally:
			holder.communicate(timeout=150)
		call.communicate(timeout=300)
		self.assertEqual((call.returncode, len(self.rows())), (0, 1))

	def test_no_program_is_started(self):
		watch = self.base / "watch.py"
		seen = self.base / "started.txt"
		self.write(watch, "import runpy, sys\nout = sys.argv.pop(1)\ndef hook(event, args):\n"
		           "\tif event in ('subprocess.Popen', 'os.system', 'os.posix_spawn', 'os.spawn', 'os.fork', 'os.forkpty', 'os.exec'):\n"
		           "\t\topen(out, 'a').write('%s %s\\n' % (event, args[:2]))\nsys.addaudithook(hook)\nsys.argv.pop(0)\n"
		           "runpy.run_path(sys.argv[0], run_name='__main__')\n")
		self.addCleanup(lambda: seen.unlink(missing_ok=True))
		for command in ("help", 'doc-search q "zebra"', "query 'select * from v_tasks'", "vectors export", "rm x"):
			env = dict(self.env, SSH_ORIGINAL_COMMAND=command)
			subprocess.run([sys.executable, "-I", str(watch), str(seen), str(self.kit / "master.py"), "gate", "--person", "reader"],
			               capture_output=True, env=env, cwd=str(self.base), timeout=600)
		self.assertEqual(seen.read_text() if seen.exists() else "", "")


def check_gate():
	if os.name == "nt":
		return "SKIP", "the gate is for sshd of a POSIX system"
	done = subprocess.run([sys.executable, "-I", os.path.abspath(__file__)], capture_output=True, text=True, timeout=3000)
	return ("PASS", done.stderr.strip().splitlines()[-1]) if done.returncode == 0 else ("FAIL", done.stderr[-3000:])


CHECKS = [("gate", check_gate)]

if __name__ == "__main__":
	unittest.main()
