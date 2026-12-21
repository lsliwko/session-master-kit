"""Find a project's own icon on the first install and offer it to the dashboard as its favicon (standard library only)."""
import os
import re
import struct
import time

MAX_DEPTH = 6
MAX_ENTRIES = 20000	# directory entries looked at; the same project gives the same answer on every run
MAX_SECONDS = 5.0	# safety net for very slow disks only
MAX_BYTES = {".svg": 262144, ".png": 262144, ".ico": 262144}
EXTENSIONS = (".svg", ".png", ".ico")
SKIP_DIRS = {"node_modules", "vendor", "venv", "env", "site-packages", "__pycache__", "build", "dist", "target", "out", "bin", "obj",
             "cache", "caches", "tmp", "temp", "bower_components", "pods", "coverage", "backup", "backups", "bak", "old", "archive"}
PLACES = {"public", "static", "assets", "asset", "docs", "doc", "resources", "res", "images", "img", "icons", "app", "web", "www", "media", "branding"}
_SQUARE_RANGE = (32, 512)


def _skip_dir(name, kit_folder):
	"""True for hidden, dependency, build, cache, backup folders and the kit itself."""
	low = name.lower()
	return (name.startswith(".") or name == kit_folder or low in SKIP_DIRS or low.endswith(("-bak", "_bak", ".bak", "-backup", "_backup"))
	        or low.startswith(("backup", "bak-", "bak_")))


def _name_tier(stem):
	"""0 favicon, 1 app icon or logo by its usual names, 2 a name that contains icon or logo, None otherwise."""
	low = stem.lower()
	if low.startswith("favicon"):
		return 0
	if re.fullmatch(r"(apple-touch-icon|app[-_]?icon|icon|logo|project[-_]?(icon|logo))([-_.]?[0-9x]+)?(-precomposed)?", low):
		return 1
	if re.search(r"(^|[-_. ])(icon|logo)s?($|[-_. ])", low) or low.endswith(("icon", "logo")):
		return 2
	return None


def _picture(path, ext):
	"""Return (width, height) read from the header (height 0 = not known, as for SVG), or None for an unreadable picture."""
	try:
		with open(path, "rb") as f:
			head = f.read(1100)
	except OSError:
		return None
	if ext == ".svg":
		return (0, 0)
	if ext == ".png":
		if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
			return struct.unpack(">II", head[16:24])
		return None
	if len(head) >= 6 and head[:4] == b"\x00\x00\x01\x00":
		count = struct.unpack("<H", head[4:6])[0]
		best = 0
		for n in range(min(count, 64)):
			entry = head[6 + 16 * n:22 + 16 * n]
			if len(entry) < 16:
				break
			best = max(best, entry[0] or 256)
		return (best, best) if best else None
	return None


def _quality(size):
	"""0 square 32..512 px (or a vector picture), 1 square outside that range, 2 not square."""
	width, height = size
	if not height:
		return 0
	if width != height:
		return 2
	return 0 if _SQUARE_RANGE[0] <= width <= _SQUARE_RANGE[1] else 1


def _posix(path):
	"""Settings hold project-relative paths with forward slashes on every system."""
	return path.replace("\\", "/")


def find(root, kit_folder="session-master-kit"):
	"""Search ROOT for a project icon -> (choice, candidates). CHOICE is the relative path with forward slashes, or None when nothing
	was found or several candidates tie; CANDIDATES lists the relative paths from the best on. Bounded by depth, entries and time."""
	root = os.path.abspath(root)
	real_root = os.path.realpath(root)
	deadline = time.monotonic() + MAX_SECONDS
	seen = 0
	found = []	# (key, relative path)
	level = [("", 0)]
	while level and seen < MAX_ENTRIES and time.monotonic() < deadline:
		nxt = []
		for rel, depth in level:
			try:
				with os.scandir(os.path.join(root, rel) if rel else root) as it:
					entries = sorted(it, key=lambda e: e.name)
			except OSError:
				continue
			for e in entries:
				seen += 1
				if seen > MAX_ENTRIES:
					break
				name_rel = rel + "/" + e.name if rel else e.name
				try:
					if e.is_symlink():
						if not os.path.realpath(e.path).startswith(real_root + os.sep) or e.is_dir():
							continue
					if e.is_dir(follow_symlinks=False):
						if depth < MAX_DEPTH and not _skip_dir(e.name, kit_folder):
							nxt.append((name_rel, depth + 1))
						continue
					stem, ext = os.path.splitext(e.name)
					ext = ext.lower()
					tier = _name_tier(stem) if ext in EXTENSIONS else None
					if tier is None or e.stat().st_size > MAX_BYTES[ext] or e.stat().st_size == 0:
						continue
					size = _picture(e.path, ext)
				except OSError:
					continue
				if size is None:
					continue
				first = rel.split("/")[0].lower() if rel else ""
				place = 0 if not rel else 1 if first in PLACES else 2
				found.append(((tier, place, _quality(size), EXTENSIONS.index(ext), depth), _posix(name_rel)))
		level = nxt
	found.sort()
	choice = None
	if found and (len(found) == 1 or found[0][0] != found[1][0]):
		choice = found[0][1]
	return choice, [p for _k, p in found]
