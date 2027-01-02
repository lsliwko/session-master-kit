"""Check whether new files in registered .smk/agents folders inherit OS compression."""
import os
import shlex
import shutil
import subprocess

from smk.base.platform_compat import PLATFORM
from smk.base.platform_compat import btrfs_inode_flags as _btrfs_flags
from smk.base.platform_compat import ntfs_compressed as _ntfs
from smk.project import folders as layout
from smk.upkeep import backup_index

NAME = "smk-compress"
WHY = "Folder compression applies to new files. Existing files stay as they are. Databases are outside these folders."


def folders():
	"""Existing .smk/agents folders of registered projects, without links or junctions."""
	paths = (os.path.join(smk, layout.AGENTS) for _key, smk in backup_index.folders())
	return sorted({path for path in paths if os.path.isdir(path) and not os.path.islink(path) and not os.path.isjunction(path)
	               and os.path.normcase(os.path.realpath(path)) == os.path.normcase(path)})


def _compact():
	path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "compact.exe")
	return path if os.path.isfile(path) else None


def _linux(path, btrfs):
	answer = _btrfs_flags(path)
	if answer is None:
		return None
	options, flags = answer
	if flags & 0x00800000 or "nodatacow" in options:	# FS_NOCOW_FL (chattr +C)
		return "Btrfs copy-on-write is disabled for %s. Compression is unavailable." % path, []
	if "nodatasum" in options:
		return "Btrfs checksums are disabled for %s. Compression is unavailable." % path, []
	enabled = {opt.partition("=")[0] for opt in options if opt.partition("=")[2] not in ("no", "none")}
	if "compress-force" in enabled:
		return "", []
	inherited = not flags & 0x400 and ("compress" in enabled or flags & 0x4)	# FS_NOCOMP_FL, FS_COMPR_FL
	if not btrfs:
		if inherited:
			return "", []
		return "Btrfs: %s needs the btrfs command to check and enable compression." % path, []
	code, text = backup_index.output([btrfs, "property", "get", path, "compression"])
	value = text.strip()
	if code != 0 or (value and not value.startswith("compression=")):
		return None
	algorithm = value.removeprefix("compression=")
	if algorithm not in ("", "none", "no") or (not algorithm and inherited):
		return "", []
	return "Btrfs: %s" % path, [btrfs, "property", "set", path, "compression", "zstd"]


def check():
	"""By folder: (warning line, argv). An empty line confirms compression. Omit failed checks."""
	rows = {}
	program = _compact() if PLATFORM == "win32" else shutil.which("btrfs")
	for path in folders():
		try:
			if PLATFORM == "win32":
				compressed = _ntfs(path)
				if compressed is not None:
					rows[path] = ("", []) if compressed else ("Windows NTFS: %s" % path, [program, "/c", path] if program else [])
			elif PLATFORM == "linux":
				answer = _linux(path, program)
				if answer is not None:
					rows[path] = answer
		except (OSError, ValueError):
			continue
	return rows


def commands(result):
	return [argv for _, argv in result.values() if argv]


def target(argv):
	return argv[2] if PLATFORM == "win32" else argv[3]


def current(argv):
	return target(argv) in folders()


def command_text(result):
	quote = subprocess.list2cmdline if PLATFORM == "win32" else shlex.join
	return "\n".join(quote(argv) for argv in commands(result))
