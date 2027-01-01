"""Compress one file in its place with the file system of macOS (decmpfs, zlib 9). Every program reads the file as before.

The compressed form is written into two extended attributes of the file while its contents stay. Then one system call sets the flag that makes
macOS read the attributes, gives the times back and frees the contents. There is no second file and no other name, so rights, access lists
and other attributes stay with the file. Until that call a stop loses nothing: the contents are there. A file that has one of the two
attributes already is left alone, also when they are what a stopped run left behind."""
import io
import os
import stat
import struct
import tempfile
import zlib

SMALL, LARGE = 4096, 1 << 30	# bytes: a file up to SMALL or above LARGE is left alone
BLOCK, PIECE = 65536, 1 << 20
COMPRESSED = 0x20	# UF_COMPRESSED
FORK, HEAD = b"com.apple.ResourceFork", b"com.apple.decmpfs"
SHORT = 3786	# a compressed form up to this size fits into HEAD
TAIL = struct.pack(">24xHHH4sHHHH8x", 28, 50, 0, b"cmpf", 0, 10, 1, 65535)	# the map of a resource fork with one resource: type cmpf, ID 1
KEPT = ("st_dev", "st_ino", "st_size", "st_mode", "st_nlink", "st_uid", "st_flags")	# what storing the attributes does not change
SEEN = KEPT + ("st_mtime_ns", "st_ctime_ns")


def fits(st, before):
	"""True for a plain file which only this user may write, with one name and no flags, neither small nor huge, unchanged since the time BEFORE."""
	return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid() and not st.st_flags and not st.st_mode & 0o7022
	        and SMALL < st.st_size <= LARGE and max(st.st_mtime, st.st_ctime) < before)


def same(a, b, names=SEEN):
	"""True when nothing changed the file between the looks A and B."""
	return all(getattr(a, n, 0) == getattr(b, n, 0) for n in names)


def _blocks(fd, size):
	return (os.pread(fd, BLOCK, at) for at in range(0, size, BLOCK))


def _is(mac, fd, name, made, size):
	"""True when the attribute NAME is exactly the first SIZE bytes of the open file MADE; with SIZE 0: none, or an empty one."""
	made.seek(0)
	return all((mac.read(fd, name, at, PIECE) or b"") == made.read(min(PIECE, size - at)) for at in range(0, size + 1, PIECE))


def _holds(mac, fd, size, short):
	"""True when the stored form, unpacked as macOS does it, equals the contents. SHORT: it is in HEAD alone."""
	index = struct.iter_unpack("<II", b"" if short else mac.read(fd, FORK, 264, -(-size // BLOCK) * 8))
	stored = [mac.read(fd, HEAD)[16:]] if short else (mac.read(fd, FORK, at + 260, length) for at, length in index)
	return all(zlib.decompress(packed) == data for packed, data in zip(stored, _blocks(fd, size), strict=True))


def compress(mac, fd, old, free, tick):
	"""Compress the file open for reading and writing as FD and seen as OLD. FREE() tells whether nobody else uses it. TICK() may raise to stop;
	it is asked only before the file is touched. -> compressed, does_not_shrink or in_use. Unless it is compressed its contents stay as they are.
	OSError also when something of ours may be left on the file, because it cannot be proven that it is still ours."""
	if any(mac.read(fd, name, 0, BLOCK) is not None for name in (HEAD, FORK)):
		return "in_use"
	times, count, index, packed = mac.times(fd), -(-old.st_size // BLOCK), b"", b""
	at = 264 + 8 * count
	with tempfile.SpooledTemporaryFile(32 * PIECE) as fork:	# the attribute, in memory or in a file without a name
		fork.seek(at)
		for data in _blocks(fd, old.st_size):
			tick()
			if b"\0" in data:
				return "does_not_shrink"	# no text
			packed = zlib.compress(data, 9)
			index += struct.pack("<II", at - 260, len(packed))
			at += fork.write(packed)
		fork.write(TAIL)
		fork.seek(0)
		fork.write(struct.pack(">4I240xI", 256, at, at - 256, len(TAIL), at - 260) + struct.pack("<I", count) + index)
		short = count == 1 and len(packed) <= SHORT
		if short:
			fork.truncate(0)
		size, stored = (-(-n // 4096) * 4096 for n in (old.st_size, 0 if short else at + len(TAIL)))	# on the disk
		if size - stored < max(4096, size / 5):
			return "does_not_shrink"
		head = struct.pack("<4sIQ", b"fpmc", 3 if short else 4, old.st_size) + (packed if short else b"")
		if not free():
			return "in_use"
		tick()
		look, made = old, {FORK: (fork, 0), HEAD: (io.BytesIO(head), 0)}	# made: how much of which attribute we stored
		try:
			for name, where in [(FORK, n) for n in range(0, 0 if short else at + len(TAIL), PIECE)] + [(HEAD, 0)]:
				if not same(os.fstat(fd), look):
					return "in_use"
				form = made[name][0]
				form.seek(where)
				mac.store(fd, name, form.read(PIECE), where)
				look, made[name] = os.fstat(fd), (form, form.tell())
			mac.sync(fd)
			if (same(look, old, KEPT) and all(_is(mac, fd, name, *made[name]) for name in made) and _holds(mac, fd, old.st_size, short)
			        and free() and same(os.fstat(fd), look)):
				mac.finish(fd, times)
				return "compressed"
			return "in_use"
		except FileExistsError:
			return "in_use"	# another program stored such an attribute first
		finally:
			for name, (form, size) in made.items():
				look = os.fstat(fd)
				if size and not getattr(look, "st_flags", 0) & COMPRESSED:
					if not _is(mac, fd, name, form, size) or not same(os.fstat(fd), look):
						raise OSError("changed during the work: attributes for the compression stay on it")
					mac.remove(fd, name)


def try_out(mac):
	"""Compress two files without a name in the current folder. OSError when this system or volume cannot do it."""
	for data in (b"a line of text\n" * 600, b"".join(b"line %d of a text\n" % i for i in range(9000))):
		with tempfile.TemporaryFile(dir=".") as f:
			f.write(data)
			f.flush()
			fd = f.fileno()
			if not mac.apfs(fd) or compress(mac, fd, os.fstat(fd), lambda: True, lambda: None) != "compressed" or os.pread(fd, len(data) + 1, 0) != data:
				raise OSError("no volume with APFS that compresses")
