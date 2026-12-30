"""Validate and discover raster pictures attached to questions."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re

M = globals().get("M")	# supplied by master._submod

if M is None:
	from smk.base import platform_compat as PC
else:
	PC = M.PC
MAX_BYTES = 64 * 1024 * 1024
_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".gif": "image/gif", ".webp": "image/webp"}
_REFERENCES = re.compile(r"""(?:^|[\s(\[=>,;])(?:`([^`\r\n]+)`|"([^"\r\n]+)"|'([^'\r\n]+)'|([^\s`'"<>()\[\]{},;]+))""")


@lru_cache(maxsize=8)
def _roots(project, home):
	"""Resolve trusted project and home anchors, leaving every referenced component unchecked until the safe open."""
	project_root = os.path.realpath(project)
	desktop_root = os.path.join(os.path.realpath(home), "Desktop")
	roots = [(os.path.join(home, "Desktop"), desktop_root), (desktop_root, desktop_root)]
	if not M.P.is_home_or_parent(project_root):
		roots.extend(((project, project_root), (project_root, project_root)))
	return roots


@lru_cache(maxsize=8192)	# text only, no file is looked at: the anchors of _roots are kept for the process as well
def _scoped_path(project, reference):
	"""Resolve a literal path under the project or Desktop before opening any of its components."""
	if not reference or any(ord(c) < 32 for c in reference) or "://" in reference:
		raise ValueError("invalid picture path")
	if reference.startswith(("~/", "~\\")):
		reference = os.path.expanduser(reference)
	if ".." in Path(reference).parts:
		raise ValueError("picture paths cannot contain '..'")
	path = os.path.normpath(os.path.join(project, reference))
	for root, anchor in _roots(project, os.path.expanduser("~")):
		try:
			if os.path.normcase(os.path.commonpath([path, root])) == os.path.normcase(root):
				return os.path.normpath(os.path.join(anchor, os.path.relpath(path, root)))
		except ValueError:
			continue
	raise ValueError("picture must be inside the project or Desktop")


def _media_type(header):
	"""Identify the allowed formats by their signatures."""
	if header.startswith(b"\x89PNG\r\n\x1a\n"):
		return "image/png"
	if header.startswith(b"\xff\xd8\xff"):
		return "image/jpeg"
	if header.startswith((b"GIF87a", b"GIF89a")):
		return "image/gif"
	if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
		return "image/webp"
	return None


def raster_type(path, header):
	"""Return the raster MIME type when its signature matches its extension."""
	expected = _TYPES.get(Path(path).suffix.lower())
	return expected if expected == _media_type(header) else None


def _check_picture(f, path):
	"""Check the opened file and return its media type and size, with the stream at offset zero."""
	if Path(path).suffix.lower() not in _TYPES:
		raise ValueError("use a PNG, JPG, JPEG, GIF or WebP picture")
	size = os.fstat(f.fileno()).st_size
	if size > MAX_BYTES:
		raise ValueError("picture exceeds 64 MB")
	mime = raster_type(path, f.read(12))
	f.seek(0)
	if not mime:
		raise ValueError("file contents do not match the picture extension")
	return mime, size


def _dimensions(f, mime):
	"""Read dimensions that are readily available in the picture header."""
	data = f.read(32 if mime != "image/jpeg" else 65536)
	if mime == "image/png" and data[12:16] == b"IHDR" and len(data) >= 24:
		return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
	if mime == "image/gif" and len(data) >= 10:
		return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
	if mime == "image/webp" and len(data) >= 30:
		if data[12:16] == b"VP8X":
			return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
		if data[12:16] == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
			return int.from_bytes(data[26:28], "little") & 0x3fff, int.from_bytes(data[28:30], "little") & 0x3fff
		if data[12:16] == b"VP8L" and data[20] == 0x2f:
			bits = int.from_bytes(data[21:25], "little")
			return 1 + (bits & 0x3fff), 1 + ((bits >> 14) & 0x3fff)
	if mime == "image/jpeg":
		i = 2
		while i + 8 < len(data) and data[i] == 0xff:
			marker = data[i + 1]
			if marker == 0xff:
				i += 1
				continue
			length = int.from_bytes(data[i + 2:i + 4], "big")
			if marker in (0xda, 0xd9) or length < 2:
				break
			if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf) and length >= 7:
				return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
			i += 2 + length
	return None


def validate(project, paths):
	"""Validate all CLI attachments before a write, preserving their first occurrence."""
	checked = []
	for raw in paths:
		try:
			path = _scoped_path(project, raw)
			with PC.picture_path(path) as f:
				_check_picture(f, path)
		except FileNotFoundError:
			raise ValueError("--picture %s: file does not exist or is unavailable" % raw)
		except (OSError, ValueError) as ex:
			raise ValueError("--picture %s: %s" % (raw, ex))
		if path not in checked:
			checked.append(path)
	return checked


def attachment(project, reference):
	"""Pin a scoped file without using the short-hash cache."""
	path = _scoped_path(project, reference)
	with PC.picture_path(path) as f:
		_check_picture(f, path)
		f.seek(0)
		digest = hashlib.file_digest(f, "sha256").hexdigest()
		size = os.fstat(f.fileno()).st_size
	return dict(path=_relative(project, path), bytes=size, sha256=digest)


def _mentioned(project, text):
	"""Extract literal picture file paths, allowing quoted spaces and Markdown code spans or links. A folder name yields nothing."""
	for match in _REFERENCES.finditer(text):
		code, double, single, bare = match.groups()
		raw = code or double or single or bare.rstrip(".!?:")
		if Path(raw).suffix.lower() in _TYPES:
			try:
				yield _scoped_path(project, raw)
			except ValueError:
				continue


def _resolved(project, references):
	"""The paths of REFERENCES that may be opened for PROJECT; the others are left out."""
	for raw in references:
		try:
			yield _scoped_path(project, raw)
		except ValueError:
			continue


def recorded(project, events):
	"""Paths that the recorded states of a question's EVENTS hold and that no event names or attaches. Earlier versions took
	such pictures from a named folder; they stay with their question."""
	named, found = set(), []
	for ev in events:
		named.update(_mentioned(project, ev.get("text") or ""))
		named.update(_resolved(project, ev.get("pictures") or ()))
		found += _resolved(project, (row["p"] for row in ev.get("snap") or ()))
	return [path for path in dict.fromkeys(found) if path not in named]


def _picture_info(path, index, dimensions):
	"""Return metadata for a current, validated picture."""
	try:
		with PC.picture_path(path) as f:
			mime, _ = _check_picture(f, path)
			size = _dimensions(f, mime) if dimensions else None
	except (OSError, ValueError):
		return None
	row = {"index": index, "name": os.path.basename(path), "available": True}
	if size and all(size):
		row.update(width=size[0], height=size[1])
	return row


def entries(project, text, attached, dimensions=False, recorded=()):
	"""Yield (metadata, path) in display order with stable indices if one picture disappears."""
	paths = dict.fromkeys(_mentioned(project, text), False)
	for raw in attached:
		try:
			paths[_scoped_path(project, raw)] = True
		except ValueError:
			continue
	for path in recorded:
		paths.setdefault(path, False)
	for index, (path, explicit) in enumerate(paths.items()):
		row = _picture_info(path, index, dimensions)
		if row is not None or explicit:
			yield row or {"index": index, "name": os.path.basename(path), "available": False}, path


def read(path):
	"""Return the bytes and MIME type, validating the opened file again before serving."""
	with PC.picture_path(path) as f:
		mime, size = _check_picture(f, path)
		body = f.read(size + 1)
	if len(body) != size or _media_type(body) != mime:
		raise ValueError("picture changed during read")
	return body, mime


# ---- rounds: which pictures are new in the newest round of a question ----
_MASTER_EVENTS = ("add", "reply", "reopen", "superseded")
_AUTHOR_EVENTS = ("ask", "followup", "answer")
SNAP_EVENTS = _MASTER_EVENTS + _AUTHOR_EVENTS + ("edit", "picture")
_HASHES = {}


def _content_id(path):
	"""Return (size, short content hash) of a picture, cached by size and modification time; None when unreadable."""
	try:
		st = os.stat(path)
		cache_key = (path, st.st_size, st.st_mtime_ns)
		if cache_key not in _HASHES:
			digest = hashlib.sha256()
			with PC.picture_path(path) as f:
				for chunk in iter(lambda: f.read(1 << 20), b""):
					digest.update(chunk)
			if len(_HASHES) > 512:
				_HASHES.clear()
			_HASHES[cache_key] = (st.st_size, digest.hexdigest()[:20])
		return _HASHES[cache_key]
	except (OSError, ValueError):
		return None


def _relative(project, path):
	"""Project-relative path with forward slashes when inside the project, else the path itself."""
	try:
		project = os.path.realpath(project)
		if os.path.normcase(os.path.commonpath([path, project])) == os.path.normcase(project):
			return os.path.relpath(path, project).replace(os.sep, "/")
	except ValueError:
		pass
	return path


def snapshot(project, text, attached, kept=()):
	"""Record the available pictures of a question at this moment: relative path, size and content hash."""
	rows = []
	for row, path in entries(project, text, attached, recorded=kept):
		ident = _content_id(path) if row.get("available") else None
		if ident:
			rows.append({"p": _relative(project, path), "s": ident[0], "h": ident[1]})
	return rows


def _snap_keys(snap):
	"""Return the set of (path, hash) pairs of the picture rows in a snapshot."""
	return {(row.get("p"), row.get("h")) for row in snap if isinstance(row, dict)}


def split(project, found, events, epoch):
	"""Split FOUND [(row, path)] into (new rows, earlier rows, round number) for the question events EVENTS.

	The newest round is the last run of consecutive master messages; it stays the newest
	while the author answers it. Baseline = the state recorded with the author message
	just before that run. A picture is new when its path and content are not in the baseline or when a later event
	names it explicitly. Events without a recorded state fall back to the file time against the baseline time.
	No author message before the newest round means every picture is new."""
	sequence = [(i, ev) for i, ev in enumerate(events) if ev.get("event") in _MASTER_EVENTS + _AUTHOR_EVENTS]
	last = next((pos for pos in range(len(sequence) - 1, -1, -1) if sequence[pos][1]["event"] in _MASTER_EVENTS), None)
	start = last
	while start:
		if sequence[start - 1][1]["event"] not in _MASTER_EVENTS:
			break
		start -= 1
	head = sequence[:start or 0]
	round_no = 1 + sum(1 for _, ev in head if ev["event"] in _AUTHOR_EVENTS)
	at = next((i for i, ev in reversed(head) if ev["event"] in _AUTHOR_EVENTS), None)
	if last is None or at is None:
		return [dict(row, new=True, round=round_no) for row, _ in found], [], round_no
	baseline = events[at]
	after = events[at + 1:]
	explicit = set()
	for ev in after:
		for raw in ev.get("pictures") or ():
			try:
				explicit.add(_scoped_path(project, raw))
			except (ValueError, TypeError):
				continue
	known = _snap_keys(baseline["snap"]) if isinstance(baseline.get("snap"), list) else None
	since = epoch(baseline.get("ts"))
	first = {}
	number = 1
	for ev in events:
		if ev.get("event") in _AUTHOR_EVENTS:
			number += 1
		for key in _snap_keys(ev["snap"]) if isinstance(ev.get("snap"), list) else ():
			first.setdefault(key, number)
	new, earlier = [], []
	for row, path in found:
		# A valid replacement belongs to its new round even while the pinned attachment is unavailable.
		ident = _content_id(path) if row.get("available") or _picture_info(path, row["index"], False) else None
		key = (_relative(project, path), ident[1] if ident else None)
		if path in explicit:
			fresh = True
		elif not ident:
			fresh = False
		elif known is not None:
			fresh = key not in known
		else:
			try:
				fresh = since is None or os.stat(path).st_mtime > since
			except OSError:
				fresh = False
		if fresh:
			new.append(dict(row, new=True, round=round_no))
		else:
			extra = {"round": first[key]} if key in first else {}
			earlier.append(dict(row, new=False, **extra))
	return new, earlier, round_no
