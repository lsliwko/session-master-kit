"""Settings and places of the log search: the "log_search" block of the kit configuration, with safe defaults for every value.
What may be stored and shown is decided in one place, Settings.decide(); every reader, the index and every answer ask it."""
import collections
import functools
import hashlib
import json
import os
import pathlib
import re
import stat
from urllib.parse import quote, unquote, urlsplit

from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.ledger import places
from smk.project import config as project_config
from smk.project import folders, registry as project_folders
from smk.project.names import Names

try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
SETTINGS = {"in_briefs", "db", "groups_file", "all_folders", "max_load", "word_sources", "embedding", "exclude_projects", "exclude_topics"}
RULES = 4  # the version of the decision below: another number tests every stored entry again
OUT = "!"  # stands for every excluded project where the project of a task is kept
UNKNOWN = "?"  # the same for a project which the ledger names in no known form
SPLIT = "\0"  # between the folders of one workspace, all in one text
BOX = "/agents/"  # the agent work folders inside a container
TASK = re.compile(r"T[0-9]+")
KEY = re.compile("[a-z][a-z0-9_-]{0,47}")  # a project key
OBJECT = re.compile(r"\ufeff?(?>\s+|//[^\n]*|/\*.*?\*/)*+\{", re.S)  # how a configuration file begins
# paths in a text: the characters which end one, the same ones where a name on the disk holds them, and what an escape stands for
_ENDS = r"\s\"'`\u201c\u201d\u2018\u2019<>|;&(){}\[\],*?=#" + ("" if os.sep == "\\" else ":")
_PIECES, _ODD = re.compile("[%s]+" % _ENDS), re.compile("[%s:]" % _ENDS)
_ESCAPED = re.compile(r"\\+(?:u([0-9a-fA-F]{4})|(.))", re.S)
_SPACE = "\ue000"  # an escaped space inside a path, until the path is looked up
_CURRENT = []

# an entry which may be stored: its project ("" for none) and the marks of the rules which its whole text passed
Kept = collections.namedtuple("Kept", "project marks")
# a working folder which may be stored: its projects (the first folder's first), the jobs [(name, its folder tells no project)], its spellings
Place = collections.namedtuple("Place", "projects jobs names")


def check_local(url):
	try:
		host = urlsplit(url).hostname
	except ValueError:
		host = None
	if host not in LOCAL_HOSTS:
		raise KitError("log_search.embedding.host must be an address of this machine (%s)" % ", ".join(LOCAL_HOSTS))


def registry():
	"""The provider registry of this kit."""
	return _KL.providers(KIT_DIR)


def current():
	"""The settings of this process, read once."""
	if not _CURRENT:
		_CURRENT.append(Settings())
	return _CURRENT[0]


def reload():
	"""Read the settings again and use them from now on."""
	_CURRENT[:] = [Settings()]
	return _CURRENT[0]


def workspace(names):
	"""The folders NAMES of one conversation as one text. Something that is no name stays in it as an unknown folder."""
	return SPLIT.join(dict.fromkeys(x if isinstance(x, str) else "" for x in names))


def _mark(text):
	return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


@functools.lru_cache(4096)
def subjects(job):
	"""Under which names the ledger tells the project of the agent job JOB: the task in its name and its run (as a mark: the name of
	an excluded job is stored nowhere)."""
	task = re.match(r"[tT]([0-9]{1,9})", job)
	return (("T" + task[1],) if task else ()) + (("J" + _mark(job),) if job else ())


def _check_files(project_dir):
	"""Refuse a configuration file which the loader passes over in silence: one that holds no object, or that is there and no file."""
	for folder in (project_config.default_project_dir(), "session-master-kit"):
		for name in project_config.CONFIG_NAMES:
			path = os.path.join(project_dir, folder, name)
			try:
				good = stat.S_ISREG(os.stat(path).st_mode)
				if good:
					with open(path, encoding="utf-8") as f:
						good = OBJECT.match(f.read())
			except (FileNotFoundError, NotADirectoryError):
				if not os.path.islink(path):
					continue
				good = False
			except (OSError, ValueError):
				good = False
			if not good:
				raise KitError("the log search needs its exclusions, and a configuration file cannot be read: " + path)
			break  # the loader takes the first one of a folder


def _block(holder, key, name, known=()):
	"""The settings KEY of HOLDER, {} when it has none. Another shape or a name which is not KNOWN stops the command: an exclusion may
	stand there which would leave nothing out."""
	value = holder.get(key, {})
	if not isinstance(value, dict):
		raise KitError("%s must be an object" % name)
	other = sorted(set(map(str, value)).difference(known)) if known else ()
	if other:
		raise KitError("%s has an unknown setting: %s" % (name, ", ".join(other)))
	return value


def _typed(block, key, kind, name):
	"""The value KEY of BLOCK, None when it is not set."""
	value = block.get(key)
	if value is not None and not isinstance(value, kind):
		raise KitError("%s.%s must be %s" % (name, key, "true or false" if kind is bool else "a text"))
	return value


def _strings(value, name):
	if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
		raise KitError("log_search.%s must be a list of texts" % name)
	return value


def _patterns(block):
	"""The compiled patterns `exclude_topics` of BLOCK. A broken one stops the run: leaving something out must never fail silently."""
	try:
		return [re.compile(p, re.I) for p in _strings(block.get("exclude_topics", []), "exclude_topics")]
	except re.error as error:
		raise KitError("log_search.exclude_topics holds a broken pattern: %s" % error)


def _number(value, default, name):
	if value is None:
		return float(default)
	if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
		raise KitError("log_search.%s must be a number, 0 or more" % name)
	return float(value)


def _unescaped(m):
	"""What an escape stands for: a character by its number, a space of a path, the end of a line, else the character itself."""
	if m[1]:
		return chr(int(m[1], 16))
	return _SPACE if m[2] == " " else "\n" if m[2] in "nrt\n" else m[2]


def spellings(text):
	"""TEXT as it is, without its escapes (JSON, shell), and with the characters which percent signs stand for."""
	out = [text]
	if "\\" in text:
		out.append(re.sub(r"[\\/]+", r"\\", text) if os.sep == "\\" else _ESCAPED.sub(_unescaped, text))
	for _ in range(3):  # also escaped more than once
		plain = unquote(out[-1].replace("%20", _SPACE)) if "%" in out[-1] else out[-1]
		if plain == out[-1]:
			break
		out.append(plain)
	return out


def _inside(path, folder):
	"""PATH is FOLDER or below it, by the text only (shorter names; the decision goes by the place on the disk)."""
	path, folder = os.path.normcase(path), os.path.normcase(folder)
	return PC.path_under(path, folder, separator=os.sep, strip="/\\")


def _absolute(project_dir, value):
	if not isinstance(value, str) or not value.strip():
		return ""
	return os.path.normpath(os.path.join(project_dir, os.path.expanduser(value)))


def database(project_dir, state, config):
	"""The database of the log search of the home PROJECT_DIR with the settings CONFIG."""
	cfg = config.get("log_search")
	return (_absolute(project_dir, cfg.get("db") if isinstance(cfg, dict) else None)
	        or os.path.join(folders.database_folder(project_dir, os.path.join(state, "rag")), "logs.sqlite"))


class Excluded:
	"""The excluded FOLDERS on the disk: does a path lead into one, however it is written. Each place is looked at once."""

	def __init__(self, folders):
		canonical = project_folders.canonical
		self.places = project_folders.Places({folder: canonical(folder) for folder in folders})
		self.real = sorted({canonical(folder) for folder in folders})
		self._gone = [PC.path_key(os.path.basename(f)) for f in self.real if not os.path.exists(f)]
		self._found, self._steps, self._beside = {}, {}, {}

	def holds(self, path):
		"""The absolute PATH, a working folder or one named in a text, is an excluded folder or lies in one."""
		return self.leads(path) is True

	def leads(self, path):
		"""True as holds(); else the names (lower case) beside the end of PATH which lead out and hold a character that ends a path in a
		text. `..` counts as the system reads it and as a shell does."""
		if not self.real:
			return ()
		if len(self._found) > 200000:
			self._found.clear()
		if path not in self._found:
			ways = {path, os.path.normpath(path)} if ".." in path else {path}
			got = [self._walk(way) if os.sep == "/" else self.places.holder(way) is not None or () for way in ways]
			self._found[path] = True in got or tuple({name for names in got for name in names})
		return self._found[path]

	def _walk(self, path):
		folder = last = os.sep
		names = [name for name in path.split(os.sep) if name and name != "."]
		for i, name in enumerate(names):
			if name == "..":
				folder = last = os.path.dirname(folder)
				continue
			step = self._step(folder, name)
			if step is True:
				return True
			if step is None:
				return self._missing(os.path.join(folder, *names[i:])) or self._odd(folder)
			folder, last = step, folder
		return self._odd(last)

	def _missing(self, path):
		"""PATH, which is not there, lies in an excluded folder which is not there either."""
		try:
			return any(name in PC.path_key(path) for name in self._gone) and self.places.holder(path) is not None
		except (OSError, ValueError):
			return False

	def _step(self, folder, name):
		"""Where NAME in the existing FOLDER is: True in an excluded folder, None nowhere, else its path without links."""
		if (folder, name) not in self._steps:
			path = os.path.join(folder, name)
			try:
				if stat.S_ISLNK(os.lstat(path).st_mode):
					found = self.places.holder(path) is not None or project_folders.real(path)
				else:
					found = self.places.at(path) is not None or path
			except (OSError, ValueError):
				found = None
			self._steps[folder, name] = found
		return self._steps[folder, name]

	def _odd(self, folder):
		"""The names for leads(): entries of FOLDER, and the way from it to an excluded folder below."""
		if folder not in self._beside:
			try:
				with os.scandir(folder) as entries:
					names = [e.name for e in entries if _ODD.search(e.name)]
			except OSError:
				names = []
			top = folder.rstrip(os.sep) + os.sep
			below = [f[len(top):] for f in self.real if f.startswith(top) and _ODD.search(f[len(top):].split(os.sep)[0])]
			self._beside[folder] = tuple({name.casefold() for name in below + [n for n in names if self._step(folder, n) is True]})
		return self._beside[folder]


class Settings:
	def __init__(self):
		providers = registry()
		projects = providers.project_registry(KIT_DIR)
		self.project_dir = projects.folder("home") if projects else providers.find_project()
		config = providers.load_config(self.project_dir, os.path.join(self.project_dir, "session-master-kit")) or {}
		if project_config.unreadable():
			raise KitError("the log search needs its exclusions, and a configuration file cannot be read: " + ", ".join(project_config.unreadable()))
		_check_files(self.project_dir)
		self.state = projects.state if projects else providers.state_dir(self.project_dir, config)
		cfg = _block(config, "log_search", "log_search", SETTINGS)
		embed = _block(cfg, "embedding", "log_search.embedding")
		self.front = os.path.join(KIT_DIR, "log-search.py")
		_typed(cfg, "db", str, "log_search")
		self.db = database(self.project_dir, self.state, config)
		self.ledger = places.configured_ledger(self.project_dir, config.get("tooling") or {})
		self.groups = self._path(_typed(cfg, "groups_file", str, "log_search")) or os.path.join(os.path.dirname(self.ledger), "keywords.jsonl")
		self.in_briefs = _typed(cfg, "in_briefs", bool, "log_search") is not False
		self.all_folders = _typed(cfg, "all_folders", bool, "log_search") is True
		self.max_load = _number(cfg.get("max_load"), max(8, 2 * (os.cpu_count() or 4)), "max_load")
		self.sources = ["syn", "emb", "co"] if cfg.get("word_sources") is None else [
			x for x in _strings(cfg["word_sources"], "word_sources") if x in ("syn", "emb", "co")]
		self.embed = _typed(embed, "enabled", bool, "log_search.embedding") is True
		self.model = str(embed.get("model") or "all-minilm")
		self.emb_min = _number(embed.get("min_score"), 0.75, "embedding.min_score")
		self.pause_while = str(embed.get("pause_while") or "")
		self.host = str(embed.get("host") or "")  # empty: the host setting of the local-model helper
		if self.embed and self.host:
			check_local(self.host)
		self.home = os.path.expanduser("~")
		table = _block(config, "projects", "projects")
		self._folders = {"home": self.project_dir}
		for key in table:
			folder = _typed(_block(table, key, "projects.%s" % key), "folder", str, "projects.%s" % key)
			if folder:
				self._folders[key] = self._path(folder)
		self.listed = Names(config, self.project_dir)
		self._names = _strings(cfg.get("exclude_projects", []), "exclude_projects")
		excluded = [self._folders[n] if n in self._folders else self._path(n) for n in self._names]
		canonical = project_folders.canonical
		self._places = project_folders.Places({key: canonical(folder) for key, folder in self._folders.items()})
		self._out = Excluded(excluded)
		# a project below an excluded folder is excluded too, also where a record names only its key
		self.excluded_keys = {key for key, folder in self._folders.items() if self._out.holds(folder)}
		# an excluded folder which is no registered project: a key which is not registered may be the one of this folder
		self._loose = any(self._places.at(canonical(folder)) is None for folder in excluded)
		self.topics = _patterns(cfg)
		self.project_topics = {key: _patterns(_block(value, "log_search", "projects.%s.log_search" % key, {"exclude_topics"})) for key, value in table.items()}
		# the ledger facts of a question say under this mark that its title passed the topics: other topics ask for the title again
		topics = [[p.pattern for p in self.topics], sorted((k, [p.pattern for p in v]) for k, v in self.project_topics.items() if v)]
		self.titles = _mark(json.dumps(topics)) if any(topics) else ""
		self._agents = [os.path.join(self.state, "agents")] + [os.path.join(f, folders.TEMP, folders.AGENTS) for f, _ in self.folders()]
		self._agent_places = project_folders.Places({f: canonical(f) for f in reversed(self._agents)})
		spelled = {x for f in excluded for x in (f, canonical(f), project_folders.real(f))}
		self._encoded = [re.sub(r"[^A-Za-z0-9]", "-", f).lower() for f in spelled]  # as programs name the log folder of a project
		spelled |= {self.short(f) for f in spelled}
		spelled |= {quote(PC.posix_path(f), safe="/:~") for f in spelled}
		parts = sorted({r"[\\/]+".join(re.escape(part) for part in re.split(r"[\\/]+", f.rstrip("/\\"))) for f in spelled}, key=len, reverse=True)
		self._mentions = re.compile("(?:%s)(?![\\w-]|\\.\\w)" % "|".join(parts), re.I if PC.path_key("A") == "a" else 0) if parts else None
		self._words, self._looked, self._named, self._marks, self._folder_mark = {}, {}, {}, {}, _mark("\n".join(self._out.real))
		# everything that decides what may be stored: another value means that the stored entries are tested again
		self.stamp = hashlib.sha1(json.dumps([RULES, sorted(self._names), self._out.real, sorted((k, canonical(f)) for k, f in self._folders.items()),
		                                      topics, self.all_folders, canonical(self.state)]).encode()).hexdigest()

	def _path(self, value):
		return _absolute(self.project_dir, value)

	def uri(self):
		"""The database address for a read-only connection."""
		return pathlib.Path(self.db).as_uri() + "?mode=ro"

	def short(self, path):
		return "~" + path[len(self.home):] if _inside(path, self.home) else path

	def folders(self):
		"""(folder, key) of the home and the registered projects which are not excluded."""
		return [(folder, key) for key, folder in self._folders.items() if key not in self.excluded_keys]

	def agent_folders(self):
		"""The folders which hold agent work folders: of the state folder and of every project which is not excluded."""
		return self._agents

	def excludes(self):
		"""Something may not be stored: a project, a topic or a topic of one project."""
		return bool(self._names or self.titles)

	def excluded_project(self, key):
		return key == OUT or key in self._names or key in self.excluded_keys or bool(self._loose and key and key not in self._folders)

	def owner(self, value):
		"""The project VALUE of a ledger record as it is kept: OUT for an excluded one, UNKNOWN for what is no project key."""
		if value in (OUT, UNKNOWN):
			return value
		if not isinstance(value, str):
			return UNKNOWN
		if value in self._folders:
			return OUT if self.excluded_project(value) else value
		if not KEY.fullmatch(value):
			return UNKNOWN
		return OUT if self.excluded_project(value) or any(p.search(value) for p in self.topics) else value

	def titled(self, owner, title, topic):
		"""The facts [project, mark] about a question of the project OWNER with this TITLE and TOPIC; without the mark its title is not
		known. The title itself is kept nowhere."""
		if not self.titles or not isinstance(title, str) or not isinstance(topic or "", str):
			return [owner]
		rules = self.topics + [p for key in (self.project_topics if owner == UNKNOWN else (owner,)) for p in self.project_topics.get(key, ())]
		return [OUT] if any(p.search(text or "") for p in rules for text in (title, topic)) else [owner, self.titles]

	def _job(self, path):
		"""(name, its folder tells no project) of the agent job whose work folder holds PATH, else None."""
		path = project_folders.real(path)
		while True:
			parent = os.path.dirname(path)
			if parent == path:
				return None
			folder = self._agent_places.at(os.path.normcase(parent))
			if folder is not None:
				return os.path.basename(path), folder == self._agents[0]
			path = parent

	def look(self, cwd):
		"""The Place of the working folder CWD, None when nothing of it may be stored: it is excluded, matches a topic, lies outside, or
		(while something is excluded) is not known. All folders of a workspace count. A folder is found by its place on the disk, however
		it is spelled."""
		if cwd in self._looked:
			return self._looked[cwd]
		inside, known, projects, jobs, names = self.all_folders, True, [], [], []
		for path in cwd.split(SPLIT):
			box = PC.posix_path(os.path.normpath(path)) if path else ""
			try:
				path.encode("utf-8")  # a broken name cannot be looked up
				if not os.path.isabs(path) and not box.startswith(BOX):
					raise ValueError("no folder of this machine")
				out, project, job = self._out.holds(path), self._places.holder(path), self._job(path)
				names += [self.short(path), self.short(project_folders.real(path))]
			except (OSError, ValueError):
				known = False
				continue
			if out:
				self._looked[cwd] = None
				return None
			if job is None and box.startswith(BOX):
				job = box.split("/")[2], True
			if job:
				jobs.append(job)
			if project and not (job and job[1]):
				projects.append(project)
			inside = inside or bool(project or job)
		stays = inside and (known or not self.excludes()) and not self._refuses(names, projects)
		self._looked[cwd] = Place(tuple(projects), tuple(jobs), tuple(names)) if stays else None
		return self._looked[cwd]

	def _refuses(self, texts, keys, bases=()):
		"""One of TEXTS holds an excluded topic (of all or of the projects KEYS) or names the folder of an excluded project, a relative
		path read from the folders BASES."""
		rules = self.topics + [p for key in keys for p in self.project_topics.get(key, ())]
		return any(self.mentions(t, bases) or any(p.search(t) for p in rules) for t in texts if t)

	def owners(self, known, job):
		"""The projects to which the agent job JOB belongs, as far as the ledger (KNOWN) tells them."""
		out = []
		for name in subjects(job):
			for x in known.get(name) or ():
				x = known.get(x) or () if TASK.fullmatch(x) else [x]
				out += [y for y in x if y not in out]
		return out

	def decide(self, known, cwd, job="", *texts, project="", subject=""):
		"""THE decision about one entry, for the index, the answers and the word groups: Kept when it may be stored and shown, else None.
		KNOWN {task, question or mark of a job: [projects and tasks]} is what the ledger says. CWD is the working folder; without one
		(None) the record names its PROJECT itself ("": it is for all), and KNOWN has the last one of the question SUBJECT with the mark
		of its title (titled()). TEXTS are the whole texts of the entry.
		What is not known counts as excluded while something is excluded: a folder without a name, a job whose task or run the ledger does
		not have yet, a project in no known form, for topics also a question whose title nobody knows."""
		sure, names, facts = True, (), known.get(subject) if subject else None
		if cwd is None:
			keys = facts[:1] if facts else [self.owner(project)] if project else []
			if keys and keys[0] in self._folders and self.look(self._folders[keys[0]]) is None:
				return None
			bases = (self._folders.get(keys[0] if keys else "home", self.project_dir),)
		else:
			place = self.look(cwd)
			if place is None:
				return None
			jobs = dict(place.jobs)
			keys = self.owners(known, job) + list(place.projects)
			for name, apart in {job: jobs.get(job, False), **jobs}.items():
				found = self.owners(known, name)
				sure = sure and bool(found or not (apart or re.match(r"[tT][0-9]", name)))
				keys += found
			names = place.names
			bases = tuple(dict.fromkeys([*cwd.split(SPLIT), *(self._folders[k] for k in keys if k in self._folders)]))
		sure, keys = sure and UNKNOWN not in keys, [k for k in keys if k != UNKNOWN]
		if any(map(self.excluded_project, keys)) or not sure and self._names:
			return None
		rules = tuple(sorted({k for k in (keys if sure else self.project_topics) if self.project_topics.get(k)}))
		if subject and (rules or self.topics) and (not facts or facts[1:] != [self.titles]):
			return None
		if (names, job, rules) not in self._named:
			self._named[names, job, rules] = self._refuses((job, *names), rules)
		if self._named[names, job, rules] or self._refuses(texts, rules, bases):
			return None
		if rules not in self._marks:
			patterns = [p.pattern for key in rules for p in self.project_topics[key]] + [p.pattern for p in self.topics]
			self._marks[rules] = tuple(sorted({*map(_mark, patterns), *([self._folder_mark] if self._mentions else [])}))
		return Kept(keys[0] if keys else "", self._marks[rules])

	def shows(self, keys, texts):
		"""A question or task may be shown as a whole: every project of KEYS and every one of its TEXTS stays. A project which is only a name
		has no folder: its key is left out only when it is named itself."""
		names = [key for key in keys if key not in self._folders and self.listed.row_of_key(key)]
		return (not any(key in self._names for key in names) and not self._refuses(texts, names)
		        and all(self.decide({}, None, "", *texts, project=key) for key in keys if key not in names))

	def again(self, known, kind, project, job, cwd, text):
		"""The decision about a stored entry, by what is stored with it."""
		if kind == "ledger":
			return self.decide(known, None, "", text, project=project or UNKNOWN, subject=text.split(" ", 1)[0])
		if cwd is None:  # its folder was no text and was not kept
			return None if self.excludes() or not (self.all_folders or project in self._folders) else Kept(project, ())
		return self.decide(known, cwd, job, text)

	def allowed(self, cwd):
		"""May a session of the working folder CWD be stored at all."""
		return self.look(cwd) is not None

	def job_of(self, cwd):
		"""The agent job whose work folder holds CWD (the first folder of a workspace), else ""."""
		place = self.look(cwd.split(SPLIT)[0])
		return place.jobs[0][0] if place and place.jobs else ""

	def refuses(self, text):
		"""TEXT holds a topic excluded for all or names an excluded folder."""
		return self._refuses((text,), ())

	def mentions(self, text, bases=()):
		"""TEXT names a place in the folder of an excluded project, a relative path read from the folders BASES. Only a word with a
		separator can be a path."""
		if not self._mentions or not ("/" in text or "\\" in text or "%" in text):
			return False
		for plain in spellings(text):
			if self._mentions.search(plain.replace(_SPACE, " ")):
				return True
			if os.sep in plain:
				beside = set()
				for word in plain.split():
					if os.sep in word:
						found = self._words.get((word, bases))
						if found is None:
							found = self._words[word, bases] = self._leads_out(word, bases)
						if found is True:
							return True
						beside.update(found)
				if beside and any(name in plain.replace(_SPACE, " ").casefold() for name in beside):
					return True
		return False

	def _leads_out(self, word, bases):
		"""True when a path in WORD leads into an excluded folder, else the names of Excluded.leads(): the text may go on with one."""
		beside = set()
		if len(self._words) > 200000:
			self._words.clear()
		if "file:" in word.lower():
			word = re.sub(r"(?i)file:(?:[\\/]{2}[^\\/]*)?(?:[\\/]+(?=[a-z]:)|(?=[\\/]))", " ", word)
		if "$" in word:
			word = re.sub(r"\$(?:HOME\b|\{HOME\})", lambda _: self.home, word)
		for piece in _PIECES.split(word):
			piece = piece.lstrip("@+^")
			if os.sep not in piece:
				continue
			for name in {piece, piece.rstrip(".!") or piece}:  # the end of a sentence is no part of it
				name = name.replace(_SPACE, " ")
				if name[0] == "~":
					name = os.path.expanduser(name)
				if os.path.isabs(name):
					paths = [name]
				else:
					paths = [os.path.join(base, name) for base in bases if os.path.isabs(base)]
					if name[0] == "-" and os.sep in name:  # -I/a/path
						paths.append(name[name.index(os.sep):])
				for path in paths:
					found = self._out.leads(path)
					if found is True:
						return True
					beside.update(found)
		return tuple(beside)

	def nameable(self, path):
		"""The name of a log may be stored: it can be written, holds no excluded topic and no excluded folder, also not written
		with dashes."""
		try:
			path.encode("utf-8")
		except UnicodeEncodeError:
			return False
		return not (self._refuses((path, self.short(path)), self.project_topics) or any(e in path.lower() for e in self._encoded))

	def is_ledger(self, path):
		return path == self.ledger or path.startswith(self.ledger + ".history")
