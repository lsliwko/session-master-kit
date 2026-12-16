"""Find local path references in question messages and validate them for desktop opening."""
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote

PC = M.PC

_REFERENCE = re.compile(r"""(?P<link>!?\[(?P<label>[^\[\]\r\n]*)\]\(
	[ \t]*(?P<dest><[^<>\r\n]+>|(?:[^\s()<>]|\([^\r\n()]*\))+)
	(?:[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^\r\n()]*\)))?[ \t]*\))
	|(?P<quoted>\x60[^\x60\r\n]+\x60|"[^"\r\n]+"|(?<!\w)'[^'\r\n]+'(?!\w)|<[^<>\r\n]+>)
	|(?P<bare>[^\s\x60"'<>()[\]{},;]+)""", re.X)


def references(text):
	"""Yield the source span, display label and local-path candidate for each text reference."""
	for match in _REFERENCE.finditer(text):
		start, end = match.span()
		if match["link"]:
			reference = match["dest"]
			if reference.startswith("<"):
				reference = reference[1:-1]
			if not reference.lower().startswith("file:"):
				reference = unquote(reference)
			label = match["label"] or reference
		elif match["quoted"]:
			start, end = start + 1, end - 1
			label = reference = text[start:end]
		else:
			label = reference = match["bare"].rstrip(".!?:")
			end = start + len(reference)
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
