"""Code of write-gate-hook.py: the script is a thin entry point that loads this module."""
import json, ntpath, os, re, sys


KIT_DIR = globals().get("KIT_DIR") or sys.modules["smk_kit_loader"].KIT_DIR	# the hook script sets the kit folder before this module runs
_KL = sys.modules["smk_kit_loader"]
P = _KL.providers(KIT_DIR)

# Installed in <project>/session-master-kit/ -> the project is the folder above it; config in that folder (or .claude/)
from smk import project as _project  # noqa: E402
from smk.hooks import edit_paths  # noqa: E402
_REC = _project.build(KIT_DIR)
PROJECT, CONFIG = _REC.path, _REC.config
_dirs = CONFIG.get("gate_dirs", [])
DIRS = [str(d) for d in (_dirs if isinstance(_dirs, (list, tuple)) else []) if d]
INSTALL = str(CONFIG.get("gate_install_command") or "tools/install.py")
_STATE = _REC.state
FLAG = os.path.expanduser(os.environ.get("WRITE_GATE_FLAG") or CONFIG.get("gate_flag") or os.path.join(_STATE, "install-gate.on"))
WRITE_RE = re.compile(r"(^|[;&|\s])(cp|mv|rsync|tee|ln|install|dd|touch)\s|>>?|open\([^)]*['\"][wa]|open\(.*?['\"][rbt]*[wax+][bt+]*['\"]|write_(text|bytes)\(|shutil\.")


def hits(text, cmd=False):
	"""Return the gated folders that TEXT (a path or a shell command) mentions; backslashes count as `/` (Windows paths).
	CMD: a `cd`/`pushd` into the folder counts too, because later paths are then relative to it."""
	text = (text or "").replace("\\", "/")
	return [d for d in DIRS if d in text or (cmd and re.search(r"\b(cd|pushd)\s+\S*" + re.escape(d.rstrip("/")), text))]


def runs_install(cmd):
	"""True when the program of CMD, one command of the line, or the script of its interpreter is the install script."""
	inst = INSTALL.replace("\\", "/")
	words = [w.strip("'\"") for w in cmd.replace("\\", "/").split()]
	while words and re.match(r"\w+=", words[0]):
		words = words[1:]
	if words and re.fullmatch(r"(?:.*/)?(?:python[\d.]*|py|bash|sh)(?:\.exe)?", words[0]):
		words = [w for w in words[1:] if not w.startswith("-")]
	return bool(words) and (words[0] == inst or words[0].endswith("/" + inst))


def shell_hits(cmd, cwd):
	"""The gated folders that the shell line CMD, started in CWD, writes. A folder that is only named, in a text or as a source, does not count, unless the
	line writes to a place that the text does not tell."""
	from smk.base import flat
	if flat.KL is None:	# this script runs alone: the session modules find the kit's files through it
		flat.KL, flat.KIT = _KL, KIT_DIR
	from smk.session import shell_commands, write_places	# only here: most calls end before, with the gate off
	found, unsure = set(), False
	texts = [cmd] + [cmd.replace("\\", "/")] * any(d.replace("/", "\\") in cmd or "/" in d.strip("/") and ntpath.normpath(d) in cmd for d in DIRS)	# Windows paths
	for text in texts:
		commands = shell_commands.read(text, cwd, os.environ)
		paths = [os.path.normpath(shell_commands.plain(w.path)) + "/" for w in write_places.shell_writes(commands)]
		found |= {d for path in paths for d in hits(path)}
		unsure |= not commands or write_places.unsure_writes(commands)
	if unsure and not found:
		lines = [[c for c in line.split("|") if not runs_install(c)] for line in re.split(r";|&&|\|\||\n|(?<!>)&(?!>)", cmd)]
		lines = ["|".join(line) for line in lines if line]
		if re.search(r"\$|`|\b(?:do|then|xargs)\b|[({]", cmd):	# names pass between the commands: the line is one
			lines = ["; ".join(lines)]
		entered = [line for line in lines if re.search(r"\b(cd|pushd)\s", line)]
		for line in lines:
			if WRITE_RE.search(line):
				found = found or hits("; ".join(entered + [line]), cmd=True)
	return [d for d in DIRS if d in found]


def main():
	"""Run the hook on the payload on stdin; return the provider decision code."""
	try:
		sys.stdin.reconfigure(encoding="utf-8")
	except Exception:
		pass
	try:
		raw = json.load(sys.stdin)
	except Exception:
		return 0
	proto, data = P.normalize_hook_payload(raw)
	if not DIRS or not os.path.exists(FLAG):
		return P.emit_pre_tool_result(proto)
	tool = data.get("tool_name")
	inp = data.get("tool_input") or {}
	blocked = []
	if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
		path = inp.get("file_path") or inp.get("notebook_path")
		if path:
			path = os.path.normpath(os.path.join(inp.get("cwd") or data.get("cwd") or os.getcwd(), path))	# also from inside a gated folder
		blocked = hits(path)
	elif tool == "Bash":
		cmd = inp.get("command") or ""
		if isinstance(cmd, str) and cmd.strip():
			blocked = shell_hits(cmd, edit_paths.cwd(data, PROJECT))
	if blocked:
		reason = ("Blocked by the install gate: writes into %s go only through %s (it checks backup, verification and provenance). "
		          "Gate flag: %s" % (", ".join(blocked), INSTALL, FLAG))
		try:
			registry = _REC.registry
			if registry:
				path = inp.get("file_path") or inp.get("notebook_path") or ""
				cwd = inp.get("cwd") or data.get("cwd") or os.getcwd()
				data["project_id"] = registry.on_disk(os.path.join(cwd, path)) or "home"
			from smk.usage import run_history
			run_history.record_refusal(P, _STATE, data, "Install gate")
		except Exception:
			pass
		return P.emit_pre_tool_result(proto, denied_reason=reason)
	return P.emit_pre_tool_result(proto)
