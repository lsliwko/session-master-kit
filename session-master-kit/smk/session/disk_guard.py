"""The disk guard: below the `disk_stop_gb` of a project, commands that write much and agent starts are refused.

Everything else stays possible, so that a session can save its work and make room. File tools are never refused."""
import os
import re
import shutil

from smk.project import settings
from smk.session import shell_commands

# programs that write much whatever their words are
_ALWAYS = {"make", "gmake", "ninja", "ctest", "mvn", "mvnw", "gradle", "gradlew", "ant", "msbuild", "xcodebuild", "cc", "gcc", "g++", "clang",
           "clang++", "javac", "rustc", "pytest", "tox", "nox", "cp", "rsync", "ditto"}
_JS = ("npm", "pnpm", "yarn", "bun")
_PACKAGES = "install|i|ci|add|run|test|t|build|pack"
# program -> its subcommands that write much
_SUBCOMMANDS = {
	"git": "clone|pull|fetch", "cargo": "build|test|run|install|bench|fetch|doc|check", "go": "build|test|run|install|get|mod|generate",
	**dict.fromkeys(_JS, _PACKAGES), "pip": "install|download|wheel", "pip3": "install|download|wheel",
	"docker": "build|buildx|pull|run|compose|save|load|cp", "podman": "build|buildx|pull|run|compose|save|load|cp",
	"brew": "install|upgrade|reinstall|fetch", "apt": "install|upgrade", "apt-get": "install|upgrade", "dotnet": "build|test|publish|restore|run",
	"swift": "build|test|run", "hf": "download", "huggingface-cli": "download", "ollama": "pull|run|create", "codex": "exec|e", "opencode": "run"}
# container subcommands that have subcommands of their own -> those that write much
_INNER = {"compose": "up|run|build|pull|create", "buildx": "build|bake"}
# agent CLIs that start an agent with one of these options
_AGENT_OPTIONS = {"claude": ("-p", "--print"), "gemini": ("-p", "--prompt"), "copilot": ("-p", "--prompt"), "aider": ("-m", "--message", "--message-file")}
_MASTER_STARTS = "agent-run|copy|copy-refresh"	# the commands of master.py that start an agent or copy a project
# version, help, list-only and dry-run words: of every program, and of one; `-v` alone asks a compiler for its version
_HARMLESS = "-h|-V|help|--help|--version|-version|--dry-run|--collect-only|--co"
_DRY_LETTER = "-[A-Za-z]*n[A-Za-z]*"
_HARMLESS_OF = {
	**dict.fromkeys(("make", "gmake"), "-[nvq]|-qp|-pn|--just-print"), "ninja": "-n|-t.*", "ctest": "-N", **dict.fromkeys(("mvn", "mvnw", "yarn"), "-v"),
	**dict.fromkeys(("gradle", "gradlew"), "-[vm]|--stop"), **dict.fromkeys(("rsync", "bash", "sh", "zsh", "dash"), _DRY_LETTER),
	**dict.fromkeys(("cc", "gcc", "g++", "clang", "clang++"), "-dump.*"), "rustc": "-vV|--print(=.*)?", "tox": "-l|--listenvs", "nox": "-l|--list",
	"xcodebuild": "-list|-showsdks"}
# the words that are no work for a program: its clean targets, and for gradle the tasks that only list
_IDLE = ("clean", "distclean")
_IDLE_OF = dict.fromkeys(("gradle", "gradlew"), (*_IDLE, "tasks", "projects", "properties", "dependencies"))
_COMPILERS = ("cc", "gcc", "g++", "clang", "clang++", "javac", "rustc")
# program -> its options whose value is the next word; every other option takes none
_VALUE_OPTIONS = {"git": "-C -c --git-dir --work-tree --namespace", **dict.fromkeys(_JS, "--prefix --workspace -w --cwd -C"), "go": "-C", "codex": "-m -c",
                  **dict.fromkeys(("pip", "pip3"), "--python --log --proxy"), **dict.fromkeys(("docker", "podman"), "--context -c -H --host --log-level -l"),
                  "compose": "-f --file -p --project-name --profile --env-file --project-directory", "buildx": "--builder", "opencode": "-m", "master.py": "--project"}
# options that name the folder in which a program works
_FOLDER_OPTIONS = ("-C", "--prefix", "--git-dir", "--work-tree", "--directory", "--cwd", "--project-dir")
# scripts that are known by their name to build, test or start an agent
_SCRIPT = re.compile(r"(?:(?:test|build)(?:[-_].*)?|.*_test|run-(?:tests|packs|parallel)|.*-agent)\.(?:sh|py)")


def _subcommand(name, words, known):
	"""Where in the WORDS of NAME the subcommand stands when it is one of KNOWN, else None. Options and their values are passed over."""
	value = False
	for at, word in enumerate(words):
		if value or word.startswith(("-", "+")):
			value = not value and word in _VALUE_OPTIONS.get(name, "").split()
		elif re.fullmatch(known, word):
			return at
		else:
			break
	return None


def _only_cleans(name, words):
	"""True when WORDS name a clean target (or a gradle task that lists) and no other target. A word behind an option can be its value."""
	cleans = False
	for before, word in zip(["", *words], words):
		if word in _IDLE_OF.get(name, _IDLE) or word.endswith(":clean"):
			cleans = True
		elif not (word.startswith("-") or before.startswith("-") or "=" in word or word == "run" and name in _JS):
			return False
	return cleans


def _writes_much(command):
	"""True when COMMAND (a shell_commands.Command) builds, tests, installs, copies folders, loads models or starts an agent."""
	name, words = re.sub(r"\.(?:bat|cmd|ps1)$", "", command.name), [shell_commands.plain(w) for w in command.words[1:]]
	harmless = _HARMLESS + "|" + _HARMLESS_OF.get(name, _HARMLESS)
	if any(re.fullmatch(harmless, w) for w in words) or words == ["-v"] and name in _COMPILERS:
		return False
	if re.fullmatch(r"python[\d.]*w?|py|sh|bash|zsh|dash", name):
		at = shell_commands._skip(words, "cWX" if name.startswith("p") else "coO")
		for i, word in enumerate(words[:at]):
			if name.startswith("p") and re.fullmatch(r"-[A-Za-z]*m", word):
				module = words[i + 1:]
				return bool(module) and (module[0] in ("pytest", "unittest", "build")
				                         or module[0] == "pip" and _subcommand("pip", module[1:], _SUBCOMMANDS["pip"]) is not None)
			if re.fullmatch(r"-[A-Za-z]*c", word):
				return False
		if at >= len(words):
			return False
		name, words = os.path.basename(words[at]), words[at + 1:]
	if name == "master.py":
		return _subcommand(name, words, _MASTER_STARTS) is not None
	if _SCRIPT.fullmatch(name):
		return True
	if name in _AGENT_OPTIONS:
		return bool(set(words) & set(_AGENT_OPTIONS[name]))
	if _only_cleans(name, words):
		return False
	if name in _SUBCOMMANDS:
		at = _subcommand(name, words, _SUBCOMMANDS[name])
		if at is None:
			return name == "yarn" and all(w.startswith("-") for w in words)
		if words[at:] == ["run"] and name in ("npm", "pnpm", "yarn"):	# it lists the scripts
			return False
		inner = _INNER.get(words[at]) if name in ("docker", "podman") else None
		return not inner or _subcommand(words[at], words[at + 1:], inner) is not None
	if name not in _ALWAYS:
		return name == "cmake" and words[:1] == ["--build"]	# it builds with this option only
	if name in ("cp", "rsync") and not any(re.fullmatch("-[A-Za-z]*[rRa][A-Za-z]*|--recursive|--archive", w) for w in words):
		return False	# a single file
	targets = [w for w in words if not w.startswith("-")]
	if name == "rsync" and ("--remove-source-files" in words or targets and re.match(r"[^/]{2,}:", targets[-1])):	# it moves data away
		return False
	return name not in ("cp", "rsync", "ditto") or not all(t.endswith(".md") for t in targets[:-1])	# .md files are saved work


def _named_folder(part, folder):
	"""The folder that the last option such as `-C DIR` of PART names, as seen from FOLDER; None without one."""
	words, named = [shell_commands.plain(w) for w in part.words[1:]], None
	for at, word in enumerate(words):
		option, equals, value = word.partition("=")
		if option in _FOLDER_OPTIONS:
			named = value if equals else next(iter(words[at + 1:]), None)
	return shell_commands.joined(folder, named)


def _refusal(record, key, what):
	"""Why WHAT is refused in project KEY of the Project RECORD: its limit is set and less space is free on the disk of its folder; else None."""
	row = record.registry.rows[key] if record.registry and key != "home" else None
	limit = settings.checked("disk_stop_gb", (row or record.config).get("disk_stop_gb"), "projects.%s." % key if row else "")
	if not limit:
		return None
	try:
		free = shutil.disk_usage(row["folder"] if row else record.path).free / 1024.0 ** 3
	except OSError:	# no reading is no reason to stop
		return None
	if free >= limit:
		return None
	return ("BLOCKED (disk space): only %.2f GB free on the disk of project %s, below its limit of %g GB, so %s is refused; reading, deleting, "
	        "status files, the handover and the other master.py commands still work." % (free, key, limit, what))


def _limited(record):
	"""True when the home or a project of RECORD has a limit."""
	rows = record.registry.rows.values() if record.registry else ()
	return any(row.get("disk_stop_gb") for row in (record.config, *rows))


def _project_of(record, folder, default):
	"""The registered project of RECORD that FOLDER lies in, else DEFAULT."""
	return (record.registry.on_disk(folder) if record.registry and folder else None) or default


def shell(record, command, cwd, default):
	"""Why the shell COMMAND started in CWD is refused, else None. DEFAULT(): the project of a command outside every project.
	Without any limit the command is not even read."""
	if not _limited(record):
		return None
	for part in shell_commands.read(command, cwd, os.environ):
		if not part.remote and _writes_much(part):
			folder = shell_commands.plain(part.cwd) if part.cwd else None
			named = _named_folder(part, folder)
			key = _project_of(record, named, None) or _project_of(record, folder, None) or default()
			if reason := _refusal(record, key, "a command that writes much (%s)" % part.name):
				return reason
	return None


def agent_start(record, cwd):
	"""Why a native agent cannot be started from CWD, else None."""
	return _refusal(record, _project_of(record, cwd, "home"), "an agent start")
