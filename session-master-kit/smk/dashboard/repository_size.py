"""Allocated bytes in one repository. Run separately so low priority applies only to the walk."""
import os
from pathlib import Path
import stat
import sys

if __name__ == "__main__":
	sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from smk.base import platform_compat as PC


def allocated_bytes(root):
	"""Stay on the root device, count hard links once and never descend through links or junctions."""
	device = os.lstat(root).st_dev
	total, seen, pending = 0, set(), [root]
	while pending:
		path = pending.pop()
		try:
			info = os.lstat(path)
			if info.st_dev != device or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
				continue
			folder = stat.S_ISDIR(info.st_mode)
			if info.st_nlink > 1 and not folder:
				if info.st_ino in seen:
					continue
				seen.add(info.st_ino)
			total += PC.allocated_bytes(path, info)
			if folder:
				with os.scandir(path) as entries:
					pending.extend(e.path for e in entries)
		except OSError:	# removed during the scan or unreadable
			continue
	return total


if __name__ == "__main__":
	PC.lower_priority(strict=True)
	print(allocated_bytes(sys.argv[1]))
