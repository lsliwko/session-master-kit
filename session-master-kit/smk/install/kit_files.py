"""Record of the installed kit files: checksum of every file and a copy of the originals, both in the kit's state folder. It names the
files that differ from the install, puts originals back and saves changed files before an upgrade replaces them."""
import hashlib
import json
import os
import shutil
import time
import zipfile

from smk.base import platform_compat as PC
from smk.base import side_files
from smk.install import retired
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

RECORD, ORIGINALS, PENDING = "files.json", "originals.zip", "install.pending"


def lock_marker(path):
	"""Open the install marker PATH and lock it -> the file, or None while another process holds it. A finishing install removes its marker
	and the folder it leaves empty, so a lock counts only on the file that PATH still names; else both are made again."""
	for _ in range(100):
		try:
			f = open(path, "a+", encoding="utf-8")
		except FileNotFoundError:
			os.makedirs(os.path.dirname(path), exist_ok=True)
			continue
		try:
			free = PC.lock_try(f)
			if free and side_files._same(f, path):
				return f
		except BaseException:
			f.close()
			raise
		f.close()
		if not free:
			break
	return None


def _digest(data, name):
	"""SHA-256 of DATA, the content of the file NAME, with Windows line ends read as line feeds, so a checkout or editor that rewrites them
	raises no alarm. Not for shell scripts: sh refuses them with Windows line ends."""
	return hashlib.sha256(data if name.endswith(".sh") else data.replace(b"\r\n", b"\n")).hexdigest()


def _read(path):
	"""The bytes of PATH."""
	with open(path, "rb") as f:
		return f.read()


def _payload(dest):
	"""{path with forward slashes} of the kit files that are in DEST now."""
	from smk.install import installer
	return {r.replace(os.sep, "/") for r in installer.kit_payload(dest) if ".tmp" not in os.path.basename(r)}


def _version(dest):
	"""Version text of the kit in DEST, "" without one."""
	try:
		return _read(os.path.join(dest, "VERSION")).decode("utf-8", "replace").strip()
	except OSError:
		return ""


def _save_record(dest, data):
	"""Write the record DATA of DEST."""
	state = _KL.kit_state(dest)
	tmp = os.path.join(state, "%s.%d" % (RECORD, os.getpid()))
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(data, f)
	PC.replace_atomic(tmp, os.path.join(state, RECORD))


def record(dest, files):
	"""Record the installed FILES (paths below DEST) and keep their originals. Files in DEST that are not in FILES but that an earlier
	record or the retired list shows to be the kit's are noted and not reported as added; any other file stays reported."""
	state = _KL.kit_state(dest)
	os.makedirs(state, exist_ok=True)
	names = sorted(f.replace(os.sep, "/") for f in files)
	before = _stored(dest) or {"files": {}}
	kit_own = set(before["files"]) | set(before.get("left", ())) | set(retired.RETIRED)	# what is known to be a file of the kit
	rows = {}
	tmp = os.path.join(state, "%s.%d" % (ORIGINALS, os.getpid()))
	with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as archive:
		for name in names:
			path = os.path.join(dest, *name.split("/"))
			data, st = _read(path), os.stat(path)
			rows[name] = [st.st_size, st.st_mtime_ns, _digest(data, name), PC.mode_bits(st)]
			archive.writestr(name, data)
	PC.replace_atomic(tmp, os.path.join(state, ORIGINALS))
	_save_record(dest, {"version": _version(dest), "files": rows, "left": sorted((_payload(dest) - set(names)) & kit_own)})


def _stored(dest):
	"""The record of DEST as it is on disk, None without a readable one."""
	try:
		data = json.loads(_read(os.path.join(_KL.kit_state(dest), RECORD)))
		whole = all(len(row) == 4 for row in data["files"].values())
		return data if whole and isinstance(data["version"], str) else None
	except (OSError, ValueError, KeyError, TypeError, AttributeError):
		return None


def load(dest):
	"""The record of DEST, None without one or when it belongs to another version (installed by an older installer, or VERSION edited)."""
	data = _stored(dest)
	return data if data and data["version"] == _version(dest) else None


def mismatch(dest):
	"""Why the record of DEST cannot be compared with the kit, "" when it can or when there is none."""
	data = _stored(dest)
	if data is None:
		found = os.path.lexists(os.path.join(_KL.kit_state(dest), RECORD))
		return "the record of the install is damaged: install the kit again from a checkout" if found else ""
	if data["version"] == _version(dest):
		return ""
	return "VERSION says %s, the record of the install %s: install the kit again from a checkout, or if only VERSION was edited: " \
		"master.py kit-restore VERSION" % (_version(dest) or "nothing", data["version"])


def check(dest):
	"""(changed, missing, added) paths of DEST against its record, None without a record. A file is read only when size or time differ."""
	data = load(dest)
	return None if data is None else _differences(dest, data)


def _differences(dest, data):
	"""(changed, missing, added) paths of DEST against the record DATA."""
	changed, missing = [], []
	for name, row in sorted(data["files"].items()):
		path = os.path.join(dest, *name.split("/"))
		try:
			st = os.stat(path)
			if (st.st_size, st.st_mtime_ns) != (row[0], row[1]) and _digest(_read(path), name) != row[2]:
				changed.append(name)
		except FileNotFoundError:
			missing.append(name)
		except OSError:
			changed.append(name)
	return changed, missing, sorted(_payload(dest) - set(data["files"]) - set(data.get("left", ())))


def line(dest, kit_rel):
	"""One line that names the differing kit files, "" when there is none, no record or an install is running. Never raises."""
	try:
		marker = os.path.join(_KL.kit_state(dest), PENDING)
		if os.path.isfile(marker) and os.path.getsize(marker):
			return ""
		why = mismatch(dest)
		if why:
			return "KIT FILES: " + why
		found = check(dest)
		if not found or not any(found):
			return ""
		changed, missing, added = found
		names = changed + missing + added
		return "KIT FILES differ from the install: %d changed, %d missing, %d added (%s%s): python3 -I %s/master.py kit-check" % (
			len(changed), len(missing), len(added), ", ".join(names[:3]), ", ..." if len(names) > 3 else "", PC.posix_path(kit_rel))
	except Exception:
		return ""


def _keep(dest, names):
	"""Copy the files NAMES of DEST to a new replaced-<time> folder of the kit state -> that folder."""
	base = os.path.join(_KL.kit_state(dest), "replaced-" + time.strftime("%Y%m%d-%H%M%S"))
	folder, number = base, 1
	while os.path.lexists(folder):
		number += 1
		folder = "%s-%d" % (base, number)
	for name in names:
		copy = os.path.join(folder, *name.split("/"))
		os.makedirs(os.path.dirname(copy), exist_ok=True)
		shutil.copy2(os.path.join(dest, *name.split("/")), copy)
	return folder


def save_changed(dest, source, files, dry=False):
	"""Before an install copies FILES from SOURCE over DEST: save and name each file that somebody changed. Without a record of the
	installed version every file that will be replaced is saved, as a change cannot be told from an older release."""
	if not os.path.isdir(dest):
		return
	new = {f.replace(os.sep, "/") for f in files}

	def replaced(name):
		"""True when NAME exists in DEST and the install would give it other content."""
		old, src = os.path.join(dest, *name.split("/")), os.path.join(source, *name.split("/"))
		return os.path.isfile(old) and (name not in new or _digest(_read(old), name) != _digest(_read(src), name))

	found = check(dest)
	if found is None:
		names = sorted(n for n in new if replaced(n))
		if names:
			if dry:
				print("no record of the installed files: would keep a copy of the %d file(s) to be replaced" % len(names))
			else:
				print("no record of the installed files: the %d replaced file(s) are kept in %s" % (len(names), _keep(dest, names)))
		return
	changed, _missing, added = found
	names = [n for n in changed + [a for a in added if a in new] if replaced(n)]
	if not names:
		return
	folder = "" if dry else _keep(dest, names)
	for name in names:
		if dry:
			print("would replace your changed %s (a copy is kept)" % name if name in new else "your changed %s is no longer in the kit" % name)
		else:
			print("your changed %s is saved as %s" % (name, os.path.join(folder, *name.split("/"))))
	print("Own behaviour belongs in a plugin (session-master-kit/plugins/), not in kit files.")


def restore(dest, names, everything=False, dry=False):
	"""Put the originals of NAMES (or with EVERYTHING of all changed and missing files) back, saving a changed file first -> exit code.
	Not while an install runs or after one that did not finish."""
	old = os.path.join(dest, ".state", PENDING)	# a kit before 15.1.0 locks there
	held = []
	try:
		for path in [os.path.join(_KL.kit_state(dest), PENDING)] + ([old] if os.path.isfile(old) else []):
			held.append(lock_marker(path))
			if held[-1] is None:
				print("kit-restore: an install into %s is running" % dest)
				return 2
		held[0].seek(0)
		if held[0].read().strip():
			print("kit-restore: an install did not finish; install the kit again from a checkout")
			return 1
		return _restore(dest, names, everything, dry)
	except (OSError, KeyError, zipfile.BadZipFile) as ex:
		print("kit-restore: failed (%s: %s); install the kit again from a checkout" % (type(ex).__name__, ex))
		return 1
	finally:
		for f in held:
			if f:
				f.close()


def _restore(dest, names, everything, dry):
	"""restore() under the install lock."""
	data = _stored(dest)
	only_version = not everything and list(names) == ["VERSION"]	# the one file that may differ before the record can be trusted
	if data is None or (not only_version and data["version"] != _version(dest)):
		why = mismatch(dest) or "no record of the installed files; install the kit again from a checkout"
		print("kit-restore: " + why)
		return 1
	changed, missing, added = _differences(dest, data)
	wanted, bad = [], 0
	for name in names:
		path = os.path.abspath(name) if os.path.isabs(name) else os.path.join(dest, name)
		rel = os.path.relpath(path, dest).replace(os.sep, "/")
		prefix = os.path.basename(dest) + "/"
		if rel not in data["files"] and name.replace(os.sep, "/").startswith(prefix):
			rel = name.replace(os.sep, "/")[len(prefix):]
		if rel in data["files"]:
			wanted.append(rel)
		else:
			print("kit-restore: not an installed kit file: " + name)
			bad = 1
	if everything:
		wanted = changed + missing
	wanted = [w for w in dict.fromkeys(wanted) if w in changed or w in missing or print("unchanged " + w)]
	if wanted:
		with zipfile.ZipFile(os.path.join(_KL.kit_state(dest), ORIGINALS)) as archive:
			originals = {name: archive.read(name) for name in wanted}
		damaged = [n for n in wanted if _digest(originals[n], n) != data["files"][n][2]]
		if damaged:
			print("kit-restore: the kept originals are damaged (%s); nothing was changed" % ", ".join(damaged))
			return 1
		folders = [n for n in wanted if os.path.isdir(os.path.join(dest, *n.split("/")))]
		if folders:
			print("kit-restore: a folder stands where the file belongs (%s); move it away first, nothing was changed" % ", ".join(folders))
			return 1
		if dry:
			for name in wanted:
				print("would restore " + name)
			return bad
		have = [n for n in wanted if n in changed]
		folder = _keep(dest, have) if have else ""
		for name in wanted:
			path, mode = os.path.join(dest, *name.split("/")), data["files"][name][3]
			os.makedirs(os.path.dirname(path), exist_ok=True)
			tmp = "%s.tmp.%d.0.0" % (path, os.getpid())	# the name form that the installer cleans up
			with open(tmp, "wb") as f:
				f.write(originals[name])
			PC.apply_mode(tmp, mode)
			PC.replace_atomic(tmp, path)
			st = os.stat(path)
			data["files"][name][:2] = [st.st_size, st.st_mtime_ns]
			print("restored %s%s" % (name, " (your version: %s)" % os.path.join(folder, *name.split("/")) if name in have else ""))
		_save_record(dest, data)
		shutil.rmtree(os.path.join(_KL.kit_state(dest), "pycache"), ignore_errors=True)
	if everything:
		for name in added:
			print("added, left in place: " + name)
		if not wanted:
			print("kit-restore: nothing to restore")
	return bad
