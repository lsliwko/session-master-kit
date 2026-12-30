"""Project configuration: JSON5 reading, the configuration files of a project in load order, the merged dictionary, the stored project name.
Standard library only."""
import json
import os
import re
import sys

from smk.base import platform_compat as PC
from smk.project.folders import HOSTS, path_inside

CONFIG_NAMES = ("session-master-config.json", "session-master.json", "session-master.example.json")


class Json5Error(ValueError):
	"""Raised by json5_loads() for a document that is not valid JSON5."""


class _DuplicateSchema(Json5Error):
	"""Ambiguous settings versions cannot be replaced by defaults."""


class _Json5Parser(object):
	"""Recursive-descent parser for the JSON5 subset used by configuration files (standard library only)."""

	_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
	_NUM = re.compile(r"[+-]?(?:0[xX][0-9a-fA-F]+|Infinity|NaN|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
	_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")

	def __init__(self, text):
		"""Store the text to parse; a leading byte-order mark is ignored."""
		self.s = text[1:] if text.startswith("﻿") else text
		self.i = 0

	def fail(self, msg):
		"""Raise Json5Error with msg and the line/column of the current position."""
		line = self.s.count("\n", 0, self.i) + 1
		col = self.i - (self.s.rfind("\n", 0, self.i) + 1) + 1
		raise Json5Error("%s at line %d column %d" % (msg, line, col))

	def ws(self):
		"""Skip whitespace, // line comments and /* block comments */."""
		s, n = self.s, len(self.s)
		while self.i < n:
			c = s[self.i]
			if c in " \t\r\n﻿ ":
				self.i += 1
			elif s.startswith("//", self.i):
				j = s.find("\n", self.i)
				self.i = n if j < 0 else j + 1
			elif s.startswith("/*", self.i):
				j = s.find("*/", self.i + 2)
				if j < 0:
					self.fail("unterminated comment")
				self.i = j + 2
			else:
				break

	def parse(self):
		"""Return the single top-level value; trailing content other than whitespace/comments is an error."""
		self.ws()
		v = self.value()
		self.ws()
		if self.i != len(self.s):
			self.fail("unexpected content after the value")
		return v

	def value(self):
		"""Parse an object, array, string, number or literal at the current position."""
		if self.i >= len(self.s):
			self.fail("unexpected end of input")
		c = self.s[self.i]
		if c == "{":
			return self.obj()
		if c == "[":
			return self.arr()
		if c in "\"'":
			return self.string()
		for lit, val in (("true", True), ("false", False), ("null", None)):
			if self.s.startswith(lit, self.i) and not self._ident_char(self.i + len(lit)):
				self.i += len(lit)
				return val
		m = self._NUM.match(self.s, self.i)
		if m:
			self.i = m.end()
			t = m.group(0)
			sign = -1 if t.startswith("-") else 1
			body = t.lstrip("+-")
			if body.lower().startswith("0x"):
				return sign * int(body, 16)
			if body == "Infinity":
				return sign * float("inf")
			if body == "NaN":
				return float("nan")
			return sign * (float(body) if any(ch in body for ch in ".eE") else int(body))
		self.fail("unexpected character %r" % c)

	def _ident_char(self, j):
		"""Return True when the character at index j continues an identifier."""
		return j < len(self.s) and (self.s[j].isalnum() or self.s[j] in "_$")

	def string(self):
		"""Parse a single- or double-quoted string with JSON5 escapes (including line continuations)."""
		q = self.s[self.i]
		self.i += 1
		out = []
		s, n = self.s, len(self.s)
		while True:
			if self.i >= n:
				self.fail("unterminated string")
			c = s[self.i]
			if c == q:
				self.i += 1
				return "".join(out)
			if c == "\n":
				self.fail("line break inside a string")
			if c != "\\":
				out.append(c)
				self.i += 1
				continue
			self.i += 1
			if self.i >= n:
				self.fail("unterminated string")
			e = s[self.i]
			self.i += 1
			if e in self._ESC:
				out.append(self._ESC[e])
			elif e == "\n":
				pass
			elif e == "\r":
				if s.startswith("\n", self.i):
					self.i += 1
			elif e in "xu":
				k = 2 if e == "x" else 4
				h = s[self.i:self.i + k]
				if len(h) != k or any(ch not in "0123456789abcdefABCDEF" for ch in h):
					self.fail("bad \\%s escape" % e)
				out.append(chr(int(h, 16)))
				self.i += k
			else:
				out.append(e)

	def key(self):
		"""Parse an object key: a quoted string or an unquoted identifier."""
		if self.s[self.i] in "\"'":
			return self.string()
		m = self._IDENT.match(self.s, self.i)
		if not m:
			self.fail("expected a key")
		self.i = m.end()
		return m.group(0)

	def obj(self):
		"""Parse an object; a trailing comma before the closing brace is accepted."""
		self.i += 1
		d = {}
		while True:
			self.ws()
			if self.i >= len(self.s):
				self.fail("unterminated object")
			if self.s[self.i] == "}":
				self.i += 1
				return d
			k = self.key()
			if k == "schema" and k in d:
				raise _DuplicateSchema("duplicate schema")
			self.ws()
			if self.s[self.i:self.i + 1] != ":":
				self.fail("expected ':'")
			self.i += 1
			self.ws()
			d[k] = self.value()
			self.ws()
			c = self.s[self.i:self.i + 1]
			if c == ",":
				self.i += 1
			elif c != "}":
				self.fail("expected ',' or '}'")

	def arr(self):
		"""Parse an array; a trailing comma before the closing bracket is accepted."""
		self.i += 1
		a = []
		while True:
			self.ws()
			if self.i >= len(self.s):
				self.fail("unterminated array")
			if self.s[self.i] == "]":
				self.i += 1
				return a
			a.append(self.value())
			self.ws()
			c = self.s[self.i:self.i + 1]
			if c == ",":
				self.i += 1
			elif c != "]":
				self.fail("expected ',' or ']'")


def _settings_object(pairs):
	"""Retain last-key semantics for legacy options, never for a version."""
	if sum(key == "schema" for key, value in pairs) > 1:
		raise _DuplicateSchema("duplicate schema")
	return dict(pairs)


def json5_loads(text):
	"""Return the Python value of a JSON5 document (a JSON document is parsed by json.loads first); raise Json5Error when invalid."""
	try:
		return json.loads(text, object_pairs_hook=_settings_object)
	except ValueError:
		return _Json5Parser(text).parse()


def json5_load(path):
	"""Return the Python value of the JSON5 file at path (UTF-8, with or without BOM)."""
	with open(path, encoding="utf-8-sig") as f:
		return json5_loads(f.read())


def config_file(directory):
	"""Return the first existing configuration file of directory in CONFIG_NAMES order (new name first), or None."""
	for name in CONFIG_NAMES:
		p = os.path.join(directory, name)
		if os.path.isfile(p):
			return p
	return None


def default_project_dir():
	"""Return the project folder name of the default host (its first Provider.PROJECT_DIRS entry, registered by the providers), or "" when it has none."""
	return HOSTS["default_project_dir"]


def config_paths(project, kit_dir=None):
	"""Return the configuration files that exist, in load order: <project>/<default host folder>/ (older location), then the kit folder installed
	in the project. KIT_DIR (the running kit) counts only when that folder has no configuration file."""
	own = config_file(os.path.join(project, "session-master-kit")) or (config_file(kit_dir) if kit_dir else None)
	return [p for p in (config_file(os.path.join(project, default_project_dir())), own) if p]


_CONFIG_WARNED = set()


def load_config(project, kit_dir=None):
	"""Return the merged configuration dict (keys of the kit folder's file replace those of .claude/); unreadable files are skipped."""
	cfg = {}
	for p in config_paths(project, kit_dir):
		try:
			d = json5_load(p)
		except _DuplicateSchema as e:
			from smk.base.errors import KitError
			raise KitError(f"{p}: {e}") from e
		except Exception as e:
			if p not in _CONFIG_WARNED:  # a file with a syntax error means defaults; say so once per process
				_CONFIG_WARNED.add(p)
				sys.stderr.write("session-master: configuration file %s is not readable (%s); defaults apply\n" % (p, str(e)[:120]))
			continue
		if isinstance(d, dict):
			if "schema" in d:
				from smk.base import versions
				versions.check_version(d)
				d.pop("schema")
			cfg.update(d)
	return cfg


def unreadable():
	"""The configuration files that load_config() skipped in this process because they could not be read."""
	return sorted(_CONFIG_WARNED)


def _insert_project_name(text, settings, name):
	"""Insert the project name as the first field of a JSON5 object without reformatting existing text."""
	return insert_first_field(text, settings, "project_name", name)


def insert_first_field(text, settings, key, value):
	"""Insert KEY with the JSON-encoded VALUE as the first field of the JSON5 object TEXT (SETTINGS = its parsed fields) without reformatting."""
	parser = _Json5Parser(text)
	parser.ws()
	parser.i += 1  # opening brace of the validated object
	start = parser.i + int(text.startswith("\ufeff"))
	space = re.match(r"[ \t\r\n]*", text[start:])[0]
	newline = re.search(r"(\r?\n)([ \t]*)$", space)
	prefix = newline[0] if newline else space
	colon, comma = ": ", ""
	if settings:
		parser.ws()
		parser.key()
		offset = parser.i + int(text.startswith("\ufeff"))
		colon = re.match(r"[ \t]*:[ \t]*", text[offset:])
		colon, comma = (colon[0] if colon else ": "), ","
	elif newline:
		prefix += "\t" if "\t" in prefix else "  "
	return text[:start] + prefix + json.dumps(key) + colon + json.dumps(value, ensure_ascii=False) + comma + text[start:]


def store_project_name(project, kit_dir):
	"""Fill a missing project name in new or existing settings for explicit provider requests."""
	return save_project_name(project, kit_dir, create_only=False)


def versioned(text, settings):
	"""Tag a configuration on its next save, preserving JSON5 formatting."""
	if "schema" in settings:
		from smk.base import versions
		versions.check_version(settings)
		return text
	return insert_first_field(text, settings, "schema", 1)


def save_project_name(project, kit_dir, *, create_only):
	"""Return the saved name and path on success. With create_only, leave all existing settings intact."""
	try:
		if os.path.isfile(os.path.join(project, "tests", "run-packs.py")) and config_file(project):
			return None  # source checkout, including the fixtures that copy it
		paths = config_paths(project, kit_dir)
		if create_only and paths:
			return None
		local = os.path.join(project, "session-master-kit")
		path = next((p for p in reversed(paths) if path_inside(os.path.realpath(p), os.path.realpath(project))), None)
		if not path:
			if paths or not os.path.isdir(local):
				return None
			path = os.path.join(local, CONFIG_NAMES[0])
		if os.path.islink(path) or not path_inside(os.path.realpath(path), os.path.realpath(project)):
			return None
		from smk.project import registry	# imported here: the registry module needs configparser and html, which most commands never use
		name = registry.guess_project_name(project)
		if not name:
			return None
		text, settings, mode = "{}\n", {}, 0
		for candidate in paths:
			with open(candidate, encoding="utf-8", newline="") as stream:
				raw = stream.read()
			values = json5_loads(raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n"))
			if not isinstance(values, dict) or "project_name" in values:
				return None
			if candidate == path:
				text, settings = raw, values
				mode = PC.mode_bits(os.stat(candidate))
				if (mode and not mode & 0o222) or not os.access(candidate, os.W_OK):
					return None
		directory = os.path.dirname(path)
		directory_mode = PC.mode_bits(os.stat(directory))
		if (directory_mode and not directory_mode & 0o222) or not os.access(directory, os.W_OK):
			return None
		def replace(tmp, dest):
			"""Preserve the settings file's permission bits on the atomic replacement."""
			if path not in paths:
				if not PC.move_exclusive(tmp, dest):
					raise FileExistsError(dest)
				return
			with open(dest, encoding="utf-8", newline="") as stream:
				if stream.read() != text:
					raise OSError("settings changed during claim")
			PC.apply_mode(tmp, mode)
			PC.replace_atomic(tmp, dest)

		updated = versioned(_insert_project_name(text, settings, name), dict(settings, project_name=name))
		PC.state_files().write_file(path, updated, replace=replace)
		return name, path
	except Exception:
		return None  # a guess or a configuration write must never interrupt the claim
