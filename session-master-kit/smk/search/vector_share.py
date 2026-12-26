"""Move the cached vectors of one project to another computer (`doc-search.py vectors export|import`).

The vector store is one file for all projects. An export takes only the keys of texts that the named project holds now, as its own
indexes and files say. A key is a hash of the model's cache name (with its digest) and the text, so it fits on every computer.

File: MAGIC, 4 bytes header length (big-endian), header JSON {"format", "models": [{"tag", "name", "digest", "dim", "count"}]}, then
for each model `count` records of 20 bytes key and `dim` signed 8-bit numbers, then the SHA-256 of all bytes before it. A vector is
scaled so that its largest number is 127 and is brought back to length 1 on import.
"""
from array import array
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import struct
import tempfile

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.search import catalog, helper_llm, paths

MAGIC = b"SMKVEC01\n"
FORMAT = 1
_BATCH = 500
_TEXTS = {	# index -> (its texts with their file, the text the helper embeds)
	"doc": ("select path, heading, text from chunks", helper_llm.doc_chunk_text),
	"code": ("select path, kind, owner, name, sig, doc from sym where kind != 'ref'", helper_llm.code_symbol_text),
}


def _settings(key, project, config, rag, projects):
	"""(folder, index files) of the project KEY; an unknown or private project is refused. PROJECT is the folder of the home."""
	known = list(projects.rows) if projects else ["home"]
	if key not in known:
		raise KitError("unknown project: %s; known: %s" % (key, ", ".join(known)), code=2)
	folder, own = project, config
	if projects:
		folder, own = projects.folder(key), projects.search_config(key)
	private = (projects.rows[key] if projects and key != "home" else config).get("private")
	if private not in (None, False):	# a mistyped value keeps the project private
		raise KitError("project %s is private: nothing of it is exported" % key, code=2)
	return folder, paths.indexes(folder, own, rag, projects, key)


def _is_current(root, rel, stamp):
	"""True when REL is a file inside ROOT and still has the content the index read."""
	path = os.path.realpath(os.path.join(root, rel))
	try:
		if os.path.commonpath([root, path]) != root:
			return False
		data = Path(path).read_bytes()
	except (OSError, ValueError):
		return False
	# the docs index hashes the decoded text (line ends made "\n"), the code index the bytes
	text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").encode()
	return (stamp or "").rsplit(":", 1)[-1] in (hashlib.sha256(data).hexdigest(), hashlib.sha256(text).hexdigest())


def _project_texts(folder, indexes):
	"""(texts of the project in FOLDER, number of indexed files left out because they changed, went away or lead outside)."""
	root = os.path.realpath(folder)
	texts, left_out, read = set(), set(), 0
	for kind, (sql, shape) in _TEXTS.items():
		path = Path(indexes[kind])
		if not path.is_file():
			continue
		with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
			db.execute("begin")	# one state of the index, also while it is being updated
			owner = db.execute("select v from meta where k='root'").fetchone()
			if not owner or os.path.normcase(os.path.realpath(owner[0])) != os.path.normcase(root):
				raise KitError("the %s index %s was not made for %s: run `%s-search.py index` there" % (kind, path, root, kind), code=2)
			current = {rel for rel, stamp in db.execute("select path, stamp from files") if _is_current(root, rel, stamp) or left_out.add(rel)}
			texts.update(shape(*row) for rel, *row in db.execute(sql) if rel in current)
		read += 1
	if not read:
		raise KitError("no index of %s: run `doc-search.py index` and `code-search.py index` first" % root, code=2)
	return texts, len(left_out)


def _packed(vector):
	"""The 8-bit form of a unit vector."""
	scale = 127 / max(map(abs, vector))
	return array("b", map(round, map(scale.__mul__, vector))).tobytes()


def _stored(store, texts):
	"""{(model tag, dimension): [key + 8-bit vector]} of the vectors the store holds for TEXTS."""
	found = {}
	with closing(sqlite3.connect(Path(store).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
		for tag, in db.execute("select distinct model from emb order by model").fetchall():
			keys = sorted(helper_llm._key(tag, text) for text in texts)
			for start in range(0, len(keys), _BATCH):
				for key, vector in helper_llm.cached_units(db, tag, keys[start:start + _BATCH]):
					if vector is not None:
						found.setdefault((tag, len(vector)), []).append(bytes.fromhex(key) + _packed(vector))
	return found


def _is_export(path):
	"""True when PATH may be replaced: it does not exist or is an export."""
	try:
		with open(path, "rb") as stream:
			return stream.read(len(MAGIC)) == MAGIC
	except FileNotFoundError:
		return True


def _write(target, parts):
	"""Write PARTS and their checksum to a temporary file beside TARGET, then rename it; return the size."""
	check, temp = hashlib.sha256(), None
	try:
		handle, temp = tempfile.mkstemp(prefix=".", suffix=".tmp", dir=os.path.dirname(target))
		with os.fdopen(handle, "wb") as stream:
			for part in parts:
				check.update(part)
				stream.write(part)
			stream.write(check.digest())
			size = stream.tell()
			stream.flush()
			os.fsync(stream.fileno())
		PC.replace_atomic(temp, target)
	except OSError as ex:
		raise KitError("cannot write %s: %s" % (target, ex), code=2) from ex
	finally:
		if temp and os.path.lexists(temp):
			os.unlink(temp)
	return size


def export(target, key, *, project, config, state, rag, projects=None):
	"""Write the vectors of the project KEY to the file TARGET; return {"vectors", "texts", "models", "bytes", "left_out"}."""
	folder, indexes = _settings(key, project, config, rag, projects)
	target = os.path.abspath(target)
	try:
		replaceable = _is_export(target)
	except OSError as ex:
		raise KitError("cannot write %s: %s" % (target, ex), code=2) from ex
	if not replaceable:
		raise KitError("%s is another file, not an export: not replaced" % target, code=2)
	store = paths.embedding(project, config, state)
	try:
		texts, left_out = _project_texts(folder, indexes)
		found = _stored(store, texts) if os.path.isfile(store) else {}
	except sqlite3.Error as ex:
		raise KitError("cannot read an index or the vector store: %s" % ex, code=2) from ex
	models = []
	for (tag, dim), rows in found.items():
		name, _, digest = tag.partition("@")
		models.append(dict(tag=tag, name=name, digest=digest, dim=dim, count=len(rows)))
	if not models:
		raise KitError("no cached vector for the %d texts of %s (an export makes none)" % (len(texts), key), code=1)
	head = json.dumps(dict(format=FORMAT, models=models)).encode()
	size = _write(target, [MAGIC, struct.pack(">I", len(head)), head, *(row for rows in found.values() for row in rows)])
	return dict(vectors=sum(m["count"] for m in models), texts=len(texts), models=models, bytes=size, left_out=left_out)


def _parse(data):
	"""[(tag, dim, count, offset of the first record)] of the bytes of an export, checked whole; ValueError says what is wrong."""
	start = len(MAGIC) + 4
	if len(data) < start + 32 or not data.startswith(MAGIC):
		raise ValueError("not a vector export, or cut off")
	if hashlib.sha256(memoryview(data)[:-32]).digest() != data[-32:]:
		raise ValueError("wrong checksum: the file is cut off or altered")
	at = start + struct.unpack(">I", data[len(MAGIC):start])[0]
	try:
		head = json.loads(data[start:at])
		if head["format"] != FORMAT:
			raise ValueError("format %s, this kit reads %d" % (head["format"], FORMAT))
		models = [(m["tag"], m["dim"], m["count"]) for m in head["models"]]
	except (KeyError, TypeError, UnicodeDecodeError) as ex:
		raise ValueError("damaged header") from ex
	out = []
	for tag, dim, count in models:
		if not (isinstance(tag, str) and tag and type(dim) is int and type(count) is int and 0 < dim <= 65536 and count >= 0):
			raise ValueError("damaged header")
		out.append((tag, dim, count, at))
		at += count * (20 + dim)
	if at != len(data) - 32:
		raise ValueError("the sizes in the header do not fit the file")
	for _, dim, count, first in out:
		if any(data.count(0, place + 20, place + 20 + dim) == dim for place in range(first, first + count * (20 + dim), 20 + dim)):
			raise ValueError("an empty vector")
	return out


def _unit(record):
	"""The float32 bytes of length 1 of the 8-bit numbers RECORD."""
	numbers = array("b", record)
	scale = 1 / math.hypot(*numbers)
	return array("f", map(scale.__mul__, numbers)).tobytes()


def import_file(source, *, project, config, state):
	"""Add the vectors of the file SOURCE to the store; a vector already there stays. Return {"added", "kept", "models"}.

	The whole file is checked first and written in one transaction, so a wrong file or a failed write changes nothing.
	"""
	try:
		data = Path(source).read_bytes()
		models = _parse(data)
	except (OSError, ValueError) as ex:
		raise KitError("%s not imported: %s" % (source, ex), code=2) from ex
	added = total = 0
	try:
		with closing(helper_llm._embed_db(state, paths.embedding(project, config, state), timeout=30)) as db, db:
			db.execute("begin immediate")
			for tag, dim, count, first in models:
				if db.execute("select 1 from emb where model=? and dim!=? limit 1", (tag, dim)).fetchone():
					raise KitError("%s not imported: the store holds %s with another vector size than %d" % (source, tag, dim), code=2)
				now = helper_llm._now()
				for place in range(first, first + count * (20 + dim), 20 + dim):
					key, blob = data[place:place + 20].hex(), _unit(data[place + 20:place + 20 + dim])
					if db.execute("insert or ignore into emb values(?,?,?,?,?)", (key, tag, dim, blob, now)).rowcount:
						helper_llm._mark_unit(db, key, blob)
						added += 1
				total += count
	except sqlite3.Error as ex:
		raise KitError("%s not imported: %s" % (source, ex), code=2) from ex
	return dict(added=added, kept=total - added, models=[tag for tag, *_ in models])


def command(a, **options):
	"""Run `vectors export|import` and print what it did; return the number of vectors. OPTIONS: project, config, state, rag, projects."""
	if a.action == "import":
		del options["rag"], options["projects"]
		done = import_file(a.file, **options)
		print("vectors import: %d added, %d already here, models %s" % (done["added"], done["kept"], ", ".join(done["models"])))
		return done["added"] + done["kept"]
	done = export(a.file, a.project, **options)
	print("vectors export %s: %d vectors of %d texts, %.1f MB -> %s" % (a.project, done["vectors"], done["texts"], done["bytes"] / 1e6, a.file))
	for model in done["models"]:
		print("  model %s, %d numbers: %d" % (model["tag"], model["dim"], model["count"]))
	if done["left_out"]:
		print("  left out %d indexed file(s) that changed, went away or lead outside the project: run the index again" % done["left_out"])
	return done["vectors"]
