"""Operating-system calls of the system optimisations (backup exclusion, content-index flag). Only platform code lives here.

`Backend` is the one object the runner (system_optimisations.py) talks to; tests hand in a fake one. Each method acts on one folder
and raises OSError when the system refuses. Standard library and commands of the operating system only; nothing here needs
administrator rights, asks for a password or changes a security feature.
  - macOS: `tmutil addexclusion` / `removeexclusion` / `isexcluded` (the default, non-sudo form: a sticky exclusion stored as the
    extended attribute com.apple.metadata:com_apple_backup_excludeItem on the folder, see `man tmutil`).
  - Windows: the attribute FILE_ATTRIBUTE_NOT_CONTENT_INDEXED (0x2000) on the folder through the Win32 call SetFileAttributesW; files
    created in the folder afterwards inherit it, files that exist already are left alone.
"""
import os
import subprocess
import sys

NOT_CONTENT_INDEXED = 0x2000
INVALID_ATTRIBUTES = 0xFFFFFFFF
COMMAND_TIMEOUT = 30.0	# only the detached child runs commands


class Backend:
	"""The system calls for one platform; PLATFORM defaults to sys.platform, RUN replaces subprocess.run (tests)."""

	def __init__(self, platform=None, run=None):
		"""Remember the platform name ("darwin", "win32", "linux") and the command runner."""
		self.platform = platform or sys.platform
		self._run = run or subprocess.run

	def backup_supported(self):
		"""Return True when this system has a per-folder backup exclusion the kit can set (macOS Time Machine)."""
		return self.platform == "darwin"

	def index_supported(self):
		"""Return True when this system has a per-folder content-index flag the kit can set (Windows)."""
		return self.platform.startswith("win")

	def _tmutil(self, *args):
		"""Run tmutil with ARGS and return its stdout; OSError when it cannot run, fails or takes too long."""
		try:
			proc = self._run(["tmutil", *args], capture_output=True, text=True, timeout=COMMAND_TIMEOUT, stdin=subprocess.DEVNULL)
		except (subprocess.SubprocessError, ValueError) as e:
			from smk.base import platform_compat as PC
			raise OSError("tmutil " + args[0] + ": " + (PC.subprocess_error(e) or type(e).__name__))
		if proc.returncode != 0:
			raise OSError("tmutil %s failed: %s" % (args[0], (proc.stderr or proc.stdout or "exit %d" % proc.returncode).strip()[:120]))
		return proc.stdout or ""

	def backup_excluded(self, path):
		"""Return True when Time Machine skips PATH (own or inherited exclusion), False when it is backed up."""
		out = self._tmutil("isexcluded", path)
		if "[Excluded]" in out:
			return True
		if "[Included]" in out:
			return False
		raise OSError("tmutil isexcluded: unexpected answer")

	def backup_exclude(self, path):
		"""Exclude PATH from Time Machine (sticky exclusion, no sudo)."""
		self._tmutil("addexclusion", path)

	def backup_include(self, path):
		"""Take back an exclusion that addexclusion set on PATH."""
		self._tmutil("removeexclusion", path)

	def _win(self):
		"""Return (GetFileAttributesW, SetFileAttributesW) with typed signatures."""
		import ctypes
		from ctypes import wintypes
		k32 = ctypes.WinDLL("kernel32", use_last_error=True)
		get, put = k32.GetFileAttributesW, k32.SetFileAttributesW
		get.argtypes, get.restype = (wintypes.LPCWSTR,), wintypes.DWORD
		put.argtypes, put.restype = (wintypes.LPCWSTR, wintypes.DWORD), wintypes.BOOL
		return get, put

	def index_excluded(self, path):
		"""Return True when the folder carries the not-content-indexed attribute."""
		get, _ = self._win()
		attrs = get(path)
		if attrs == INVALID_ATTRIBUTES:
			raise OSError("cannot read the attributes of " + path)
		return bool(attrs & NOT_CONTENT_INDEXED)

	def _set_index(self, path, on):
		"""Set or clear the not-content-indexed attribute on PATH."""
		get, put = self._win()
		attrs = get(path)
		if attrs == INVALID_ATTRIBUTES:
			raise OSError("cannot read the attributes of " + path)
		attrs = attrs | NOT_CONTENT_INDEXED if on else attrs & ~NOT_CONTENT_INDEXED
		if not put(path, attrs):
			raise OSError("cannot set the attributes of " + path)

	def index_exclude(self, path):
		"""Mark PATH as not content indexed."""
		self._set_index(path, True)

	def index_include(self, path):
		"""Take back the mark that index_exclude set on PATH."""
		self._set_index(path, False)


def disk_free(path):
	"""Return (free bytes, total bytes) of the volume that holds PATH (its nearest existing parent)."""
	import shutil
	path = os.path.abspath(path)
	while not os.path.exists(path) and os.path.dirname(path) != path:
		path = os.path.dirname(path)
	usage = shutil.disk_usage(path)
	return usage.free, usage.total
