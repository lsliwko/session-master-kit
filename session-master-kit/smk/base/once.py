"""Results shared by the reads of one request."""
from contextlib import contextmanager
from contextvars import ContextVar
import copy
import os
import unicodedata

from smk.base import platform_compat as PC

_KEPT = ContextVar("once_kept", default=None)
_FILES = ContextVar("once_files", default=None)	# the folder listings of a `reads(files=True)` block


@contextmanager
def reads(files=False):
	"""Within this block `once` keeps results; an inner block uses those of the outer one. Nothing outlives the outermost block.
	FILES, for a command that only reads: `isfile` lists each folder once and `isdir` asks once for each path."""
	tokens = []
	for var, wanted in ((_KEPT, True), (_FILES, files)):
		if wanted and var.get() is None:
			tokens.append((var, var.set({})))
	try:
		yield
	finally:
		for var, token in tokens:
			var.reset(token)


def reading():
	"""Whether a `reads` block is open."""
	return _KEPT.get() is not None


def once(name, state, compute, copied=copy.deepcopy):
	"""compute() of the first call for NAME within `reads`, again when STATE is no longer equal (a ledger state: another
	object); each caller gets its own copy, made by COPIED. Without `reads` nothing is kept."""
	kept = _KEPT.get()
	if kept is None:
		return compute()
	hit = kept.get(name)
	if hit is None or hit[0] != state:
		hit = kept[name] = (state, compute())
	return copied(hit[1])


def shared(name, compute):
	"""once() for a value that no caller changes: without a state and without a copy."""
	kept = _KEPT.get()
	if kept is None:
		return compute()
	if name not in kept:
		kept[name] = compute()
	return kept[name]


def listed(name, compute):
	"""compute() of the first call for NAME while folder listings are kept (`reads(files=True)`); no caller changes the value."""
	kept = _FILES.get()
	if kept is None:
		return compute()
	key = ("listed", name)
	if key not in kept:
		kept[key] = compute()
	return kept[key]


def _fold(name):
	"""NAME as a file system that ignores case (and the Unicode form) can compare it."""
	return name.casefold() if name.isascii() else unicodedata.normalize("NFC", name).casefold()


def _listing(folder):
	"""({name: entry}, folded names) of FOLDER, both empty when there is none; None = ask the file system for each name."""
	try:
		with os.scandir(folder or ".") as found:
			names = {entry.name: entry for entry in found}
	except (FileNotFoundError, NotADirectoryError):
		return {}, set()
	except (OSError, ValueError):
		return None
	return names, {_fold(name) for name in names}


def isfile(path, link=False):
	"""os.path.isfile(PATH), with LINK os.path.lexists(PATH); within reads(files=True) answered by the listing of its folder."""
	ask = os.path.lexists if link else os.path.isfile
	kept = _FILES.get()
	if kept is None:
		return ask(path)
	folder, name = os.path.split(path)
	if name in ("", ".", "..") or PC.is_windows() and ("~" in name or name[-1] in ". "):	# other spellings of a listed name
		return ask(path)
	if folder not in kept:
		kept[folder] = _listing(folder)
	if kept[folder] is None:
		return ask(path)
	names, folded = kept[folder]
	entry = names.get(name)
	if entry is None:
		return _fold(name) in folded and ask(path)
	if link:
		return True
	try:
		return entry.is_file()
	except OSError:
		return False


def isdir(path):
	"""os.path.isdir(PATH), asked once within reads(files=True)."""
	kept = _FILES.get()
	if kept is None:
		return os.path.isdir(path)
	key = ("isdir", path)
	if key not in kept:
		kept[key] = os.path.isdir(path)
	return kept[key]


def forget_files():
	"""After a write into a folder that may be listed already."""
	kept = _FILES.get()
	if kept is not None:
		kept.clear()
