"""Export and import of the vectors of one project: made-up texts, made-up vectors, temporary projects."""
import array
import argparse
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper; a direct run gets folders of its own)
sys.path.pop(0)

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "session-master-kit"))
from smk.base.errors import KitError  # noqa: E402
from smk.project.registry import Registry  # noqa: E402
from smk.search import code_search as code, doc_search as docs, helper_llm, paths, vector_share  # noqa: E402

TAG, PLAIN, DIM = "made-up:latest@0123abcd", "other-model", 24
MAGIC = b"SMKVEC01\n"
PROJECTS = {"home": "amber", "extra": "violet", "secret": "crimson"}


def vector(text, tag=TAG):
	"""A repeatable made-up vector, not of length 1."""
	seed = hashlib.sha256((tag + text).encode()).digest()
	return [(seed[i % 32] - 127.5) * (1 + i % 3) for i in range(DIM)]


def records(path):
	"""(header, {(tag, key hex): 8-bit numbers}) of an export, read without the module under test."""
	data = Path(path).read_bytes()
	assert data[:9] == MAGIC and hashlib.sha256(data[:-32]).digest() == data[-32:]
	size = struct.unpack(">I", data[9:13])[0]
	head, at, out = json.loads(data[13:13 + size]), 13 + size, {}
	for model in head["models"]:
		for _ in range(model["count"]):
			out[model["tag"], data[at:at + 20].hex()] = array.array("b", data[at + 20:at + 20 + model["dim"]])
			at += 20 + model["dim"]
	assert at == len(data) - 32
	return head, out


def pack(head, body):
	"""A file with a correct checksum around any header and body."""
	text = json.dumps(head).encode()
	data = MAGIC + struct.pack(">I", len(text)) + text + body
	return data + hashlib.sha256(data).digest()


class VectorShare(unittest.TestCase):
	"""Three indexed projects (one private) and one store that holds the vectors of all of them."""

	@classmethod
	def setUpClass(cls):
		"""Index once; every test reads these and works on its own copy of the store."""
		temp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(temp.cleanup)
		cls.base = Path(temp.name).resolve()
		cls.state, cls.rag = cls.base / "state", cls.base / "rag"
		cls.roots = {key: cls.base / key for key in PROJECTS}
		for folder in (cls.state, cls.rag, *cls.roots.values()):
			folder.mkdir()
		for key, word in PROJECTS.items():
			cls.write(cls.roots[key] / "README.md", "# %s\n\n%s notes of this project\n\n## Shared\n\nsame words everywhere\n" % (word, word))
			cls.write(cls.roots[key] / "demo.py", "def %s_call():\n    \"\"\"Run %s.\"\"\"\n" % (word, word))
		env = {k: v for k, v in os.environ.items() if k not in ("CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_COPY")}
		environment = patch.dict(os.environ, env, clear=True)
		environment.start()
		cls.addClassCleanup(environment.stop)
		cls.config = {"helper_llm": {"embed_db": str(cls.base / "store.sqlite")},
		              "projects": {"extra": {"folder": str(cls.roots["extra"])},
		                           "secret": {"folder": str(cls.roots["secret"]), "private": True}}}
		cls.registry = Registry(str(cls.roots["home"]), str(cls.state), cls.config, str(cls.rag))
		for key in PROJECTS:
			cls.index(key)
		cls.texts = {key: cls.index_texts(key) for key in PROJECTS}
		cls.master = cls.base / "master.sqlite"
		every = sorted(set().union(*cls.texts.values()) | {"a question nobody indexed"})
		for tag in (TAG, PLAIN):
			cls.embed(cls.master, every, tag)

	@staticmethod
	def write(path, text):
		"""Bytes as given, on every system."""
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(text.encode())

	@classmethod
	def databases(cls, key):
		"""The index files of KEY, where the search tools keep them."""
		found = paths.indexes(str(cls.roots["home"]), cls.registry.search_config(key), str(cls.rag), cls.registry, key)
		for path in found.values():
			os.makedirs(os.path.dirname(path), exist_ok=True)
		return found

	@classmethod
	def index(cls, key):
		"""Index KEY with the two indexers."""
		found = cls.databases(key)
		with patch.multiple(docs, PROJECTS=None, CFG={}, DEFAULT_GLOBS=["**/*.md"], EXCLUDE=()), \
		     patch.object(docs, "db_path", return_value=found["doc"]):
			docs.cmd_index(docs.parse_args(["index", "--root", str(cls.roots[key]), "--force-root"]), quiet=True)
		with patch.multiple(code, PROJECTS=None, project_config=lambda root: {"code_search": {"extensions": [".py"]}}), \
		     patch.object(code, "db_path", return_value=found["code"]):
			code.cmd_index(code.parse_args(["index", "--root", str(cls.roots[key]), "--force-root"]), quiet=True)

	@classmethod
	def index_texts(cls, key):
		"""What `helper index` would embed for KEY."""
		found = cls.databases(key)
		with closing(sqlite3.connect(found["doc"])) as db:
			texts = {helper_llm.doc_chunk_text(*row) for row in db.execute("select heading, text from chunks")}
		with closing(sqlite3.connect(found["code"])) as db:
			texts |= {helper_llm.code_symbol_text(*row) for row in
			          db.execute("select kind, owner, name, sig, doc from sym where kind != 'ref'")}
		assert len(texts) >= 3, texts
		return texts

	@classmethod
	def embed(cls, store, texts, tag=TAG, make=vector):
		"""Store vectors the way the kit stores them."""
		cfg = {"embed_model": tag, "embed_db": str(store)}
		helper_llm.cached_embeddings(cfg, str(cls.state), list(texts), time.monotonic() + 60,
		                             embed_fn=lambda _, part, timeout=None: [make(t, tag) for t in part])

	def setUp(self):
		"""A store and an output folder of its own."""
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.work = Path(temp.name).resolve()
		self.store = self.work / "store.sqlite"
		shutil.copy(self.master, self.store)
		self.out = self.work / "vectors.smkvec"
		self.there = self.work / "there.sqlite"

	def options(self, store=None):
		"""The settings of the home with STORE as the vector store."""
		config = dict(self.config, helper_llm={"embed_db": str(store or self.store)})
		return dict(project=str(self.roots["home"]), config=config, state=str(self.state))

	def export(self, key="extra", target=None, config=None, **more):
		"""Run one export."""
		options = self.options()
		options["config"].update(config or {})
		registry = Registry(options["project"], str(self.state), options["config"], str(self.rag))
		return vector_share.export(target or self.out, key, rag=str(self.rag), projects=registry, **{**options, **more})

	def take(self, source=None, store=None):
		"""Run one import into the second computer's store."""
		return vector_share.import_file(source or self.out, **self.options(store or self.there))

	def rows(self, store=None):
		"""Every row of a store, markers included; [] without a store."""
		store = store or self.there
		if not store.exists():
			return []
		with closing(sqlite3.connect(store)) as db:
			return sorted(db.execute("select key, model, dim, vec, checksum from emb left join emb_unit using(key)"))

	def keys(self, texts, tags=(TAG, PLAIN)):
		"""The cache keys of TEXTS."""
		return {(tag, helper_llm._key(tag, t)) for tag in tags for t in texts}

	def test_only_the_named_project(self):
		"""No key of another project, not of a private one and not of a text that is in no index."""
		for key, other in (("extra", "home"), ("home", "extra")):
			with self.subTest(key=key):
				result = self.export(key)
				found = set(records(self.out)[1])
				self.assertFalse(found & self.keys(self.texts[other] - self.texts[key]))
				self.assertEqual(found, self.keys(self.texts[key]))
				self.assertEqual(result["vectors"], len(found))

	def test_private_and_unknown_projects_are_refused(self):
		"""Nothing is written, whatever truthy value the setting has."""
		for key, config in (("secret", None), ("home", {"private": True}), ("home", {"private": "yes"}), ("nobody", None)):
			with self.subTest(key=key, config=config):
				with self.assertRaises(KitError):
					self.export(key, config=config)
				self.assertEqual(list(self.work.glob("*.smkvec*")), [])

	def test_without_a_project_list_only_home(self):
		"""One project: its key is `home`; no other name leads anywhere."""
		options = self.options()
		options["config"] = {"helper_llm": {"embed_db": str(self.store)}}
		rag = str(self.databases("home")["doc"].rsplit(os.sep, 1)[0])
		with self.assertRaises(KitError):
			vector_share.export(self.out, "extra", rag=rag, **options)
		self.assertGreater(vector_share.export(self.out, "home", rag=rag, **options)["vectors"], 0)

	def test_only_texts_that_are_there_now(self):
		"""A changed, a removed and a linked-away file of the index give no key."""
		root = self.roots["extra"]
		self.addCleanup(self.index, "extra")
		self.write(root / "gone.md", "# gone\n\nremoved later\n")
		self.write(root / "edit.md", "# edit\n\nold words\n")
		self.write(root / "linked.md", "# linked\n\nwill point outside\n")
		self.index("extra")
		added = self.index_texts("extra") - self.texts["extra"]
		self.assertEqual(len(added), 3)
		self.embed(self.store, added)
		(root / "gone.md").unlink()
		self.write(root / "edit.md", "# edit\n\nnew words\n")
		outside = self.work / "outside.md"
		outside.write_bytes((root / "linked.md").read_bytes())
		(root / "linked.md").unlink()
		try:
			os.symlink(outside, root / "linked.md")
		except OSError:
			pass  # Windows without the right to make links: the file is then simply gone
		self.addCleanup((root / "linked.md").unlink, missing_ok=True)
		self.addCleanup((root / "edit.md").unlink)
		result = self.export()
		self.assertEqual(set(records(self.out)[1]), self.keys(self.texts["extra"]))
		self.assertEqual(result["left_out"], 3)

	def test_index_of_another_folder_is_refused(self):
		"""An index file that was made for another root is no source of texts."""
		for kind in ("doc", "code"):
			with self.subTest(kind=kind):
				found = self.databases("extra")
				other = dict(found, **{kind: self.databases("secret")[kind]})
				with patch.object(paths, "indexes", return_value=other), self.assertRaises(KitError):
					self.export()
				self.assertFalse(self.out.exists())

	def test_nothing_to_export_writes_nothing(self):
		"""An empty export is an error, not an empty file."""
		with closing(sqlite3.connect(self.store)) as db, db:
			db.execute("delete from emb")
		with self.assertRaises(KitError):
			self.export()
		self.assertFalse(self.out.exists())

	def test_import_adds_and_never_overwrites(self):
		"""A vector made here stays; the added ones are unit vectors, marked, close to the originals; models stay apart."""
		self.export()
		own = sorted(self.texts["extra"])[0]
		self.embed(self.there, [own], make=lambda t, tag: [1.0] * DIM)
		before = self.rows()
		result = self.take()
		total = 2 * len(self.texts["extra"])
		self.assertEqual((result["added"], result["kept"]), (total - 1, 1))
		after = {row[0]: row for row in self.rows()}
		self.assertEqual(after[before[0][0]], before[0])
		self.assertEqual(len(after), total)
		with closing(sqlite3.connect(self.there)) as db:
			for tag in (TAG, PLAIN):
				keys = [helper_llm._key(tag, t) for t in sorted(self.texts["extra"] - {own})]
				for key, got in helper_llm.cached_units(db, tag, keys):
					self.assertEqual(after[key][4], hashlib.sha256(after[key][3]).digest(), "no unit marker")
					self.assertAlmostEqual(math.hypot(*got), 1, places=5)
					with closing(sqlite3.connect(self.store)) as source:
						(_, want), = helper_llm.cached_units(source, tag, [key])
					self.assertGreater(math.sumprod(got, want), 0.999)
		self.assertEqual(self.take()["added"], 0)

	def test_broken_files_change_nothing(self):
		"""Cut, altered, of another version or with sizes that do not fit: refused before the store is touched."""
		self.export()
		good = self.out.read_bytes()
		size = struct.unpack(">I", good[9:13])[0]
		head, body = json.loads(good[13:13 + size]), good[13 + size:-32]
		first = head["models"][0]
		def altered(**change):
			return dict(head, models=[dict(first, **change), *head["models"][1:]])
		last = head["models"][-1]["dim"]
		cases = {
			"empty": b"", "not ours": b"SQLite format 3\0" + bytes(200), "cut": good[:-7], "cut early": good[:11],
			"one bit": good[:-40] + bytes([good[-40] ^ 1]) + good[-39:], "longer": good + b"\0",
			"version": pack(dict(head, format=2), body), "count": pack(altered(count=first["count"] + 1), body),
			"dimension": pack(altered(dim=DIM + 1), body), "negative": pack(altered(count=-1), body),
			"body cut": pack(head, body[:-1]), "body longer": pack(head, body + b"\0"),
			"zero vector": pack(head, body[:-last] + bytes(last)), "no header": pack([], body),
		}
		self.embed(self.there, ["made here"])
		before = self.rows()
		for name, data in cases.items():
			with self.subTest(name):
				self.out.write_bytes(data)
				with self.assertRaises(KitError):
					self.take()
				self.assertEqual(self.rows(), before)
		with self.assertRaises(KitError):
			self.take(self.work / "missing")

	def test_other_size_of_the_same_model_is_refused(self):
		"""A store never holds one model with two sizes."""
		self.export()
		self.embed(self.there, ["made here"], PLAIN, make=lambda t, tag: [1.0] * (DIM + 1))	# the second model of the file
		before = self.rows()
		with self.assertRaises(KitError):
			self.take()
		self.assertEqual(self.rows(), before)

	def test_target_is_replaced_whole_and_only_an_export(self):
		"""Another file is never overwritten; a failed export leaves the last one and no temporary file."""
		for target in (self.store, self.roots["extra"] / "README.md"):
			before = target.read_bytes()
			with self.assertRaises(KitError):
				self.export(target=target)
			self.assertEqual(target.read_bytes(), before)
		self.export()
		old = self.out.read_bytes()
		self.export()
		with patch.object(os, "replace", side_effect=OSError("disk full")), self.assertRaises(KitError):
			self.export()
		self.assertEqual(self.out.read_bytes(), old)
		self.assertEqual(sorted(p.name for p in self.work.iterdir() if not p.name.startswith("store.sqlite")), ["vectors.smkvec"])

	def test_works_beside_a_search_and_an_index_run(self):
		"""An open read, and a writer that lets go after a moment, stop neither export nor import."""
		self.export()
		self.embed(self.there, ["made here"])
		with closing(sqlite3.connect(self.there)) as reader, closing(sqlite3.connect(self.databases("extra")["doc"])) as writer:
			reader.execute("begin")
			reader.execute("select count(*) from emb").fetchone()
			writer.execute("begin immediate")
			writer.execute("delete from chunks")
			self.export()
			self.assertEqual(set(records(self.out)[1]), self.keys(self.texts["extra"]))
			self.assertGreater(self.take()["added"], 0)
			writer.rollback()

	def test_command_line(self):
		"""`doc-search.py vectors export PROJECT FILE` and `vectors import FILE` of an installed kit."""
		home = self.work / "home"
		kit = home / "session-master-kit"
		shutil.copytree(ROOT / "session-master-kit", kit,
		                ignore=shutil.ignore_patterns("plugins", "briefs", "__pycache__", "session-master*.json"))
		(home / ".git").mkdir()	# the root of the made-up project, wherever the temporary folder lies
		self.write(home / "README.md", "# teal\n\nteal notes\n")
		(kit / "session-master-config.json").write_text(json.dumps({"private": False}))
		env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_"))}
		env.update(HOME=str(self.work), USERPROFILE=str(self.work), SESSION_MASTER_DIR=str(self.work / "state"),
		           SESSION_MASTER_SERVER="off", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONDONTWRITEBYTECODE="1")

		def run(*args, code=0):
			done = subprocess.run([sys.executable, "-I", "-B", str(kit / "doc-search.py"), *args], env=env, cwd=home,
			                      capture_output=True, text=True, timeout=120)
			self.assertEqual(done.returncode, code, done.stdout + done.stderr)
			return done.stdout + done.stderr

		run("index")
		with closing(sqlite3.connect(home / ".smk" / "db" / "docs.sqlite")) as db:
			texts = [helper_llm.doc_chunk_text(*row) for row in db.execute("select heading, text from chunks")]
		store = home / ".smk" / "db" / "helper-embed.sqlite"
		self.embed(store, texts)
		self.assertIn("%d vector" % len(texts), run("vectors", "export", "home", str(self.out)))
		store.unlink()
		self.assertIn("%d added" % len(texts), run("vectors", "import", str(self.out)))
		self.assertIn("unknown project", run("vectors", "export", "nobody", str(self.out), code=2))


if __name__ == "__main__":
	unittest.main()
