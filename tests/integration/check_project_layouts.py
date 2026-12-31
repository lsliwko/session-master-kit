"""Compare two kit folders on the same project layouts: exit codes, output and every file of the state folder, byte for byte.

    SMK_OLD_KIT=<folder of an older kit> python3 -I tests/integration/check_project_layouts.py

Without SMK_OLD_KIT the check prints SKIP. Each layout is built twice (one tree per kit under a common temporary folder), the same list of
commands and hooks runs in both, and times, process ids, temporary folder names and the root of the tree are normalised before the
comparison. Layouts: default folders, configured state folder, environment overrides, project outside the kit folder, several projects,
missing, old and JSON5 configuration, read-only state folder, paths with spaces and non-ASCII letters, a worktree, a taken state folder.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)
from itlib import Skip, wrap as _wrap  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NEW_KIT = os.path.join(ROOT, "session-master-kit")
_VERSIONS = {}
SKIP = ("__pycache__", ".state", "plugins", "briefs", "*.pyc", "session-master-config.json", "session-master.json",
        "session-master.example.json", ".DS_Store")
PAYLOAD = {"session_id": "s-harness", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls docs"},
           "prompt": "hello", "model": {"id": "claude-x", "display_name": "X"}}
READ = {"session_id": "s-harness", "hook_event_name": "PostToolUse", "tool_name": "Read",
        "tool_input": {"file_path": "docs/a.md"}, "tool_response": {"content": "x"}}
WRITE = {"session_id": "s-harness", "hook_event_name": "PreToolUse", "tool_name": "Write",
         "tool_input": {"file_path": "docs/handover.md", "content": "x"}}
AGENT = {"session_id": "s-harness", "hook_event_name": "PreToolUse", "tool_name": "Agent",
         "tool_input": {"description": "d", "prompt": "do a thing", "subagent_type": "general-purpose"}}
STATUS = {"session_id": "s-harness", "model": {"display_name": "X"}, "rate_limits": {"five_hour": {"used_percentage": 10}}}

# (script, args, stdin payload)
STEPS = [
	("master", ["status"], None), ("master", ["who"], None), ("master", ["projects"], None),
	("master", ["claim", "harness"], None), ("master", ["status"], None), ("master", ["am-i"], None),
	("master", ["t-add", "--title", "T one", "first task"], None), ("master", ["q-add", "--title", "Q one", "first question"], None),
	("master", ["t-list"], None), ("master", ["q-list"], None), ("master", ["post", "--from", "w", "report text"], None),
	("master", ["inbox"], None), ("master", ["ack", "1"], None), ("master", ["procs"], None), ("master", ["ledger-stats"], None),
	("master", ["hook"], PAYLOAD), ("master", ["prompt-hook"], PAYLOAD), ("master", ["post-hook"], READ),
	("master", ["stop-hook"], {"session_id": "s-harness", "hook_event_name": "Stop"}),
	("master", ["session-hook"], {"session_id": "s-harness", "hook_event_name": "SessionStart"}),
	("master", ["agent-hook"], AGENT), ("master", ["report", "--days", "7"], None),
	("write-gate-hook", [], WRITE), ("agent-brief-hook", [], AGENT), ("context-cap-hook", [], PAYLOAD),
	("main-context-hook", [], PAYLOAD), ("reread-guard-hook", [], READ), ("statusline", [], STATUS),
	("session-stats", ["--days", "1"], None), ("todo-open", [], None), ("feedback-ledger", [], None),
	("code-search", ["index"], None), ("code-search", ["def", "shared_symbol"], None), ("doc-search", ["index"], None),
	("doc-search", ["q", "SharedWord"], None), ("kit_cli", ["dashboard", "--help"], None),
	("master", ["t-list"], None), ("master", ["status"], None),
]


def fixture(name, base, kit_src, kind):
	"""Build the layout NAME below BASE with the kit KIT_SRC; return (project folder, cwd, environment extras, kit folder)."""
	home = os.path.join(base, "home")
	os.makedirs(home)
	proj = os.path.join(base, "w", "proj") if kind not in ("spaces",) else os.path.join(base, "w", "my proj \u00e4\u00f6 \u0142\u00f3d\u017a")
	extras = {"SESSION_MASTER_STATE_ROOT": os.path.join(base, "root")}
	cfg_dir = os.path.join(proj, "session-master-kit")
	kit = cfg_dir
	if kind == "outside":
		kit = os.path.join(base, "tools", "kit")
		extras["SESSION_MASTER_PROJECT_DIR"] = proj
	os.makedirs(proj)
	os.makedirs(os.path.dirname(kit), exist_ok=True)
	shutil.copytree(kit_src, kit, ignore=shutil.ignore_patterns(*SKIP))
	with open(os.path.join(kit, "VERSION"), encoding="ascii") as f:
		_VERSIONS[base] = f.read().strip()
	for sub, text in (("docs", "# Heading\n\nSharedWord here\n"), ("src", "def shared_symbol():\n    return 1\n")):
		os.makedirs(os.path.join(proj, sub), exist_ok=True)
		with open(os.path.join(proj, sub, "a.md" if sub == "docs" else "a.py"), "w", encoding="utf-8") as f:
			f.write(text)
	config = None
	if kind == "configured":
		config = {"state_dir": "mystate", "project_name": "Cfg Name"}
	elif kind == "json5":
		with open(os.path.join(kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			f.write("// comment\n{state_dir: 'st5', /* c */ protected_files: ['docs/handover.md',], master_only_commands: ['rm -rf',],}\n")
	elif kind == "old":
		os.makedirs(os.path.join(proj, ".claude"))
		with open(os.path.join(proj, ".claude", "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump({"state_dir": "oldstate", "private_marker": "x"}, f)
		with open(os.path.join(kit, "session-master.example.json"), "w", encoding="utf-8") as f:
			json.dump({"state_dir": "examplestate", "handover_file": "docs/h.md"}, f)
	elif kind == "broken":
		with open(os.path.join(kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			f.write("{not json")
	elif kind == "several":
		other = os.path.join(base, "w", "other")
		os.makedirs(os.path.join(other, "docs"))
		with open(os.path.join(other, "docs", "g.md"), "w", encoding="utf-8") as f:
			f.write("SharedWord other\n")
		config = {"project_name": "Home X", "projects": {"extra": {"folder": other, "rules": ["rules.md"]}}}
	elif kind == "env":
		extras["SESSION_MASTER_DIR"] = os.path.join(base, "envstate")
	elif kind == "taken":
		taken = os.path.join(base, "root", "proj")
		os.makedirs(taken)
		with open(os.path.join(taken, "project.json"), "w", encoding="utf-8") as f:
			json.dump({"path": os.path.join(base, "elsewhere", "proj")}, f)
		os.makedirs(os.path.join(base, "elsewhere", "proj"))
	elif kind == "worktree":
		main = os.path.join(base, "w", "main")
		os.makedirs(os.path.join(main, ".git", "worktrees", "proj"))
		with open(os.path.join(proj, ".git"), "w", encoding="utf-8") as f:
			f.write("gitdir: %s\n" % os.path.join(main, ".git", "worktrees", "proj"))
	if config is not None:
		with open(os.path.join(kit, "session-master-config.json"), "w", encoding="utf-8") as f:
			json.dump(config, f)
	if kind == "readonly":
		os.makedirs(os.path.join(base, "root", "proj"))
		os.chmod(os.path.join(base, "root", "proj"), stat.S_IRUSR | stat.S_IXUSR)
	return proj, extras, kit


def env_for(base, extras):
	"""Clean environment of one run."""
	env = {k: v for k, v in os.environ.items() if not any(x in k for x in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SMK_", "SESSION_ID"))}
	env.update(HOME=os.path.join(base, "home"), USERPROFILE=os.path.join(base, "home"), SESSION_MASTER_PID=str(os.getpid()),
	           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1", PYTHONHASHSEED="0")
	env.update(extras)
	return env


def run_steps(proj, kit, env, steps):
	"""Run STEPS; return a list of (label, exit code, stdout, stderr)."""
	out = []
	for script, args, payload in steps:
		cmd = [sys.executable, "-I", os.path.join(kit, script + ".py")] + list(args)
		try:
			r = subprocess.run(cmd, cwd=proj, env=env, input=(str(payload) if type(payload).__name__ == "Raw" else json.dumps(payload)) if payload is not None else "", text=True,
			                   capture_output=True, timeout=600, errors="replace")
			out.append((script + " " + " ".join(args), r.returncode, r.stdout, r.stderr))
		except subprocess.TimeoutExpired:
			out.append((script + " " + " ".join(args), "timeout", "", ""))
	return out


_NORM = [
	(re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?"), "<time>"),
	(re.compile(r"\b1[67]\d{8}(\.\d+)?\b"), "<epoch>"),
	(re.compile(r"\b\d{2}:\d{2}:\d{2}\b"), "<hms>"),
	(re.compile(r"\"(pid|ppid|port)\": ?\d+"), "\"\\1\": <n>"),
	(re.compile(r"(?i)\bpid[ =:]\d+"), "pid <n>"),
	(re.compile(r"\b\d+(\.\d+)? ?(ms|s|min|h|d) (ago|old)\b"), "<ago>"),
	(re.compile(r"smk-[A-Za-z0-9._-]+-[0-9a-f]{8}-[a-z-]+-\w{8}"), "<tmp>"),
	(re.compile(r"\b\d+\.\d+s\b"), "<secs>"),
	(re.compile(r"indexed \d+/\d+ files changed, \+\d+ symbols/refs, total \d+ symbols"), "indexed <n> files"),	# the kit folder itself is indexed: its size differs
	(re.compile(r"(?m)^(indexed <n> files, <secs>, db )\d+( MB)$"), r"\1<size>\2"),
	(re.compile(r"\"changed\":\d+"), "\"changed\":<n>"),
	(re.compile(r"\[?\b\d+ files?, \d+ (symbols|chunks)\b"), "<counts>"),
	(re.compile(r"\bB\d{8}-\d{6}\b"), "<batch>"),
	(re.compile(r"\b([A-Za-z0-9._-]{1,24})-[0-9a-f]{8}\b"), "\\1-<hash>"),
	(re.compile(r"\"ms\": ?[\d.]+"), "\"ms\": <num>"),
	(re.compile(r"\"(start|started|created|ts|time|updated|seen|at|elapsed|age)[a-z_]*\": ?[\d.]+"), "\"<k>\": <num>"),
]


def norm(text, base):
	"""TEXT with the tree root and times, process ids and temporary names replaced."""
	version = _VERSIONS.get(base)
	if version:
		# Match only this fixture's version in history, reports and state records.
		text = text.replace("kit=" + version + " ", "kit=<KIT_VERSION> ")
		text = re.sub(r"; kit " + re.escape(version) + r"(?=\)|\n|$)", "; kit <KIT_VERSION>", text)
		text = text.replace("\n  " + version.ljust(10) + " ", "\n  <KIT_VERSION> ")
		text = text.replace('"kit": "' + version + '"', '"kit": "<KIT_VERSION>"')
		text = text.replace('"kit":"' + version + '"', '"kit":"<KIT_VERSION>"').replace('"kit_version": "' + version + '"', '"kit_version": "<KIT_VERSION>"')
	for root in sorted({base, os.path.realpath(base), os.path.normcase(base), os.path.normcase(os.path.realpath(base))}, key=len, reverse=True):
		for form in (root, json.dumps(root)[1:-1], root.replace(os.sep, "/")):	# plain, escaped as in JSON files (Windows backslashes), forward slashes
			text = text.replace(form, "<R>")
	for rx, rep in _NORM:
		text = rx.sub(rep, text)
	return text


def trace_end(err):
	"""ERR with a Python traceback reduced to its last line (file names and line numbers of the frames change when code moves)."""
	if "Traceback (most recent call last)" not in err:
		return "<state folder not writable>" if err.startswith("ERROR: the state folder ") and " cannot be written (" in err else err	# one line since the clear message
	lines = [x for x in err.splitlines() if x.strip()]
	return "<state folder not writable>" if lines[-1].startswith("PermissionError") and ".flock" in lines[-1] else "Traceback: " + lines[-1]


def side_file(rel):
	"""True for the running files and the side files (locks, hashes, backups): their place depends on the version."""
	if any(x in "/" + rel for x in ("/server-start/", "/server-requests/", "/ledger-lock-")):	# one per server start, answers under random names, wait times
		return True
	return rel.startswith(("pycache/", ".state/", "machine/files/")) or rel.endswith((".flock", ".views.json", ".bak", ".decision-exports.json", "dashboard-port"))


def tree(root, base):
	"""{relative path: normalised bytes} of every file below ROOT (cache folders and lock files that carry only times excluded)."""
	files = {}
	for d, dirs, names in os.walk(root):
		dirs[:] = sorted(x for x in dirs if x not in ("pycache", "__pycache__"))
		for n in sorted(names):
			p = os.path.join(d, n)
			rel = norm(os.path.relpath(p, root).replace(os.sep, "/"), base)
			if n.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm")):
				files[rel] = b"<sqlite>"
				continue
			try:
				with open(p, "rb") as f:
					data = f.read()
			except OSError:
				data = b"<unreadable>"
			files[rel] = norm(data.decode("utf-8", "replace"), base).encode("utf-8")
	return files


def run_layout(kind, kit_src, base):
	"""Run all steps on the layout KIND; return (results, state trees of every folder that exists)."""
	proj, extras, kit = fixture(kind, base, kit_src, kind)
	env = env_for(base, extras)
	results = run_steps(proj, kit, env, STEPS)
	results = [(a, b, "<KIT_VERSION>\n" if a == "master version" and c == _VERSIONS[base] + "\n" else norm(c, base),
	            norm(trace_end(d), base)) for a, b, c, d in results]
	trees = {}
	for sub in ("root", "envstate", os.path.join("w", "proj", "mystate"), os.path.join("w", "proj", "st5"), os.path.join("w", "proj", "oldstate"),
	            os.path.join("w", "proj", "examplestate"), "w/other"):
		p = os.path.join(base, sub)
		if os.path.isdir(p):
			trees[sub] = tree(p, base)
	for sub in ("docs", ".claude"):
		p = os.path.join(proj, sub)
		if os.path.isdir(p):
			trees["proj/" + sub] = tree(p, base)
	return results, trees


def unreadonly(base):
	"""Make every folder below BASE writable so that it can be deleted."""
	for d, dirs, _files in os.walk(base):
		for x in dirs:
			try:
				os.chmod(os.path.join(d, x), 0o755)
			except OSError:
				pass


def compare(old_kit, kinds, say=print):
	"""Run the layouts KINDS with the kit folder OLD_KIT and with this checkout's kit; print one line per layout through SAY and return the number of differences."""
	total = 0
	for kind in kinds:
		with tempfile.TemporaryDirectory(prefix="smk-lay-") as tmp:
			tmp = os.path.realpath(tmp)
			res = {}
			for label, src in (("old", old_kit), ("new", NEW_KIT)):
				base = os.path.join(tmp, label)
				os.makedirs(base)
				res[label] = run_layout(kind, src, base)
			diffs = []
			(ro, to), (rn, tn) = res["old"], res["new"]
			for a, b in zip(ro, rn):
				if a[1:] != b[1:]:
					diffs.append("command %s: exit %s/%s\n  old out: %s\n  new out: %s\n  old err: %s\n  new err: %s" % (
						a[0], a[1], b[1], a[2][:300], b[2][:300], a[3][:300], b[3][:300]))
			for sub in sorted(set(to) | set(tn)):
				fo, fn = to.get(sub, {}), tn.get(sub, {})
				for rel in sorted(set(fo) | set(fn)):
					if side_file(rel):
						continue
					if fo.get(rel) != fn.get(rel):
						diffs.append("file %s/%s: %s" % (sub, rel, "only old" if rel not in fn else "only new" if rel not in fo else
						             "differs\n  old: %r\n  new: %r" % (fo[rel][:300], fn[rel][:300])))
			nfiles = sum(len(v) for v in tn.values())
			say("%s layout %s: %d commands, %d state files, %d differences" % ("PASS" if not diffs else "FAIL", kind, len(rn), nfiles, len(diffs)))
			for d in diffs[:12]:
				say("    " + d.replace("\n", "\n    "))
			total += len(diffs)
			unreadonly(tmp)
	return total


def kit_folder(root):
	"""The kit folder of ROOT (a checkout root or the kit folder itself)."""
	return root if os.path.basename(root.rstrip("/\\")) == "session-master-kit" else os.path.join(root, "session-master-kit")


KINDS = ["default", "configured", "json5", "old", "broken", "several", "env", "outside", "spaces", "taken", "worktree", "readonly"]


def older_kit():
	"""The older kit of SMK_OLD_KIT. The comparisons with an older kit are for refactorings: releases change output on purpose, so without it they SKIP."""
	old = os.environ.get("SMK_OLD_KIT")
	if not old:
		raise Skip("SMK_OLD_KIT is not set (the comparison with an older kit runs only when it names one)")
	return old


def _check(kinds=KINDS):
	"""Integration check: this kit and the older kit give the same results on all layouts."""
	lines = []
	total = compare(kit_folder(older_kit()), kinds, lines.append)
	assert not total, "\n".join(lines)
	return "%d layouts, %d commands each, state folders identical to the released kit" % (len(KINDS), len(STEPS))


_run = _wrap(_check)
_run.shards = {kind: _wrap(lambda k=kind: _check([k])) for kind in KINDS}
_run.time_limit = 4500 if os.name == "nt" else 2000	# twelve layouts of 38 commands with two kits
CHECKS = [("project_layouts", _run)]


def main():
	"""Command line: SMK_OLD_KIT names the older kit (a checkout root or its kit folder); optional arguments name layouts. Returns the number of differences."""
	old = os.environ.get("SMK_OLD_KIT")
	if not old:
		print("SKIP check_project_layouts: SMK_OLD_KIT is not set")
		return 0
	total = compare(kit_folder(old), sys.argv[1:] or KINDS)
	print("%s total differences: %d" % ("PASS" if not total else "FAIL", total))
	return total


if __name__ == "__main__":
	sys.exit(1 if main() else 0)
