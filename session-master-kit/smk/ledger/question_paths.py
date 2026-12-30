"""Find local path references in question messages and validate them for desktop opening."""
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote

M = globals().get("M")	# supplied by master._submod

if M is None:
	from smk.base import platform_compat as PC
else:
	PC = M.PC
PREVIEW_MAX_BYTES = 8 * 1024 * 1024
PREVIEW_MAX_NAMES = 1000
PREVIEW_TEXT = "text/plain; charset=utf-8"
_PRIVATE_NAME = re.compile(
	r"(?:^|[ ._-])(?:secrets?|credentials?|passwords?|passwd|tokens?|"
	r"(?:api|access|private)[ _-]?keys?|service[ _-]?accounts?)(?:$|[ ._-])", re.I
)
_PRIVATE_FILES = {"auth.json", "kubeconfig", "netrc", "shadow", "htpasswd", "id_dsa",
                  "id_ecdsa", "id_ecdsa_sk", "id_ed25519", "id_ed25519_sk", "id_rsa"}
_PRIVATE_SUFFIXES = {".env", ".key", ".pem", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk"}
_BINARY_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]")

# The one rule for web addresses: everything up to a space, an angle bracket or a quote; _address() cuts what follows it.
_ADDRESS = re.compile(r"""(?P<url>(?i:https?)://[^\s\x60"<>]+)""")
_PAIRS = {")": "(", "]": "[", "}": "{"}
_TRAILING = ".,;:!?'*”’»…–—"
_REFERENCE = re.compile(r"""(?P<link>!?\[(?P<label>[^\[\]\r\n]*)\]\(
	[ \t]*(?P<dest><[^<>\r\n]+>|(?:[^\s()<>]|\([^\r\n()]*\))+)
	(?:[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^\r\n()]*\)))?[ \t]*\))
	|(?P<quoted>\x60[^\x60\r\n]+\x60|"[^"\r\n]+"|(?<!\w)'[^'\r\n]+'(?!\w)|<[^<>\r\n]+>)
	|(?P<url>(?i:https?)://[^\s\x60"<>]+)
	|(?P<bare>(?:(?!(?i:https?)://)[^\s\x60"'<>()[\]{},;])+)""", re.X)


def _address(found):
	"""Drop trailing punctuation and closing brackets that the address does not open."""
	while found[-1] in _TRAILING or found[-1] in _PAIRS and found.count(found[-1]) > found.count(_PAIRS[found[-1]]):
		found = found[:-1]
	return found


def references(text):
	"""Yield the source span, display label and local-path candidate for each text reference."""
	for match in _REFERENCE.finditer(text):
		start, end = match.span()
		if match["link"]:
			reference = match["dest"]
			if reference.startswith("<"):
				reference = reference[1:-1]
			if not re.match(r"(?:file:|https?://)", reference, re.I):
				reference = unquote(reference)
			label = match["label"] or reference
		elif match["quoted"]:
			start, end = start + 1, end - 1
			label = reference = text[start:end]
			addresses = list(_ADDRESS.finditer(text, start, end))
			if addresses:
				for found in addresses:
					url = _address(found["url"])
					yield found.start(), found.start() + len(url), url, url
				continue
		elif match["url"]:
			label = reference = _address(match["url"])
			end = start + len(reference)
		else:
			label = reference = match["bare"].rstrip(".!?:")
			end = start + len(reference)
			# A path set in bold is the path, not the bold marks around it.
			bold = re.fullmatch(r"\*\*(?![*/])(.*[^*/])\*\*", reference)
			if bold:
				start, end = start + 2, end - 2
				label = reference = bold[1]
			# An ordinary word can also be the name of a project file or folder.
			if not ("." in reference or "/" in reference or "\\" in reference
			        or reference == "~" or reference.lower().startswith("file:")
			        or re.search(r"\b(?:open|folder|directory)[ \t]+\Z", text[max(0, start - 32):start], re.I)
			        or re.match(r"[ \t]+(?:folder|directory)\b", text[end:end + 32], re.I)):
				continue
		if reference:
			yield start, end, label, reference


def _inside(path, roots):
	"""Check full path components against either trusted root."""
	for root in roots:
		try:
			path.relative_to(root)
			return True
		except ValueError:
			continue
	return False


def _private_part(name):
	"""Filter hidden and secret-like path components."""
	return (name.startswith(".") and name != ".." or _PRIVATE_NAME.search(name) is not None
	        or name.lower() in _PRIVATE_FILES or Path(name).suffix.lower() in _PRIVATE_SUFFIXES)


def _scoped_parts(path, roots):
	"""Include the matched scope and its descendants, excluding its parents."""
	for root in roots:
		try:
			return (root.name, *path.relative_to(root).parts)
		except ValueError:
			continue
	return path.parts


class QuestionPaths:
	"""Resolve paths against the question's project and dashboard user's home."""

	def __init__(self, project):
		"""Keep both the configured and canonical roots for scope checks."""
		self.project, self.home = Path(project).absolute(), Path.home().absolute()
		self.roots = (self.project.resolve(), self.home.resolve())

	def resolve(self, reference):
		"""Return the resolved regular file or directory and its original spelling, if allowed."""
		try:
			path = Path(PC.local_desktop_path(reference))
			if path.parts and path.parts[0] == "~":
				path = self.home.joinpath(*path.parts[1:])
			path = self.project / path
			if not _inside(Path(os.path.abspath(path)), self.roots + (self.project, self.home)):
				return None
			resolved = path.resolve(strict=True)
			if _inside(resolved, self.roots) and (resolved.is_file() or resolved.is_dir()):
				return resolved, path
		except (OSError, ValueError, RuntimeError):
			pass
		return None

	def parts(self, text, cache):
		"""Return plain text and links for existing scoped paths, preserving surrounding text."""
		parts = []
		pos = 0
		for start, end, label, reference in references(text):
			if re.fullmatch(r"https?://\S+", reference, re.I):
				if start > pos:
					parts.append({"text": text[pos:start]})
				parts.append({"text": label, "url": reference})
				pos = end
				continue
			if reference not in cache:
				cache[reference] = self.resolve(reference) is not None
			if cache[reference]:
				if start > pos:
					parts.append({"text": text[pos:start]})
				parts.append({"text": label, "reference": reference})
				pos = end
		if pos < len(text):
			parts.append({"text": text[pos:]})
		return parts

	def preview_path(self, reference, *, regular_only=False):
		"""Validate a local browser preview target before opening it."""
		result = self.resolve(reference)
		if result is None:
			raise ValueError("This path no longer exists or is unavailable.")
		path, original = result
		if regular_only and (not path.is_file() or path != original.parent.resolve() / original.name):
			raise ValueError("Expected a regular file.")
		parts = _scoped_parts(original, (self.project, self.roots[0], self.home, self.roots[1]))
		if any(_private_part(part) for part in (*parts, *_scoped_parts(path, self.roots))):
			raise ValueError("This path is unavailable for browser preview.")
		return path

	def preview(self, reference):
		"""Read a bounded browser preview of a scoped path."""
		path = self.preview_path(reference)
		if path.is_dir():
			with PC.picture_path(str(path), directory=True) as names:
				names = sorted(name for name in names if not _private_part(name))
			lines = [ascii(name) if _BINARY_CONTROLS.search(name) or "\n" in name or "\r" in name else name
			         for name in names[:PREVIEW_MAX_NAMES]]
			if len(names) > PREVIEW_MAX_NAMES:
				lines.append("More names omitted.")
			return ("\n".join(lines) + "\n" if lines else "This folder has no previewable entries.\n").encode(
				"utf-8", "backslashreplace"), PREVIEW_TEXT
		with PC.picture_path(str(path)) as stream:
			size = os.fstat(stream.fileno()).st_size
			body = stream.read(PREVIEW_MAX_BYTES + 1) if size <= PREVIEW_MAX_BYTES else None
		if body is None or len(body) > PREVIEW_MAX_BYTES:
			return b"This file exceeds the 8 MiB preview limit.\n", PREVIEW_TEXT
		from smk.base.binding import for_master
		from smk.ledger import question_pictures
		mime = for_master(question_pictures, M._submod).raster_type(path, body[:12])
		if mime:
			return body, mime
		try:
			if not _BINARY_CONTROLS.search(body.decode("utf-8")):
				return body, PREVIEW_TEXT
		except UnicodeDecodeError:
			pass
		return b"This file type is unavailable for browser preview.\n", PREVIEW_TEXT

	def open(self, reference):
		"""Recheck the path and open it, or show the folder containing a launchable target."""
		result = self.resolve(reference)
		if result is None:
			raise ValueError("This path no longer exists or is unavailable.")
		path, original = result
		mode = path.stat().st_mode
		directory = stat.S_ISDIR(mode)
		if not (directory or stat.S_ISREG(mode)):
			raise ValueError("This path is unavailable.")
		target = PC.desktop_reveal_folder(path, original, mode)
		if target is not None:
			if not _inside(target, self.roots):
				raise ValueError("The containing folder is outside the allowed locations.")
			PC.open_desktop_path(target, directory=True)
			return "revealed"
		PC.open_desktop_path(path, directory=directory)
		return "opened"
