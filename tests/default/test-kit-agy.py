#!/usr/bin/env python3
"""The Gemini program is agy (any OS, Python 3.12+, stdlib only): the name of the retired program appears in the kit only where it is
read for older installs, that name means antigravity, an older .gemini folder is left alone and `helper ask` and the installer use
agy. Usage: python3 test-kit-agy.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitagy-")
atexit.register(shutil.rmtree, T, ignore_errors=True)
ok = tkit.ok

OLD = re.compile(r"gemini[-_ ]?cli|apply.gemini|gemini_settings|/compress\b|compressionThreshold|GEMINI_SESSION_ID|PreCompress"
                 r"|\.gemini/(settings|skills)|[\"'`]gemini( -|[\"'`]\s*,\s*[\"']-)|which\([\"']gemini", re.I)
# the only lines that may hold the old name: the compatibility table and the sentences that tell an older install about it
ALLOWED = {
	"session-master-kit/smk/providers/gemini.py": ('OLD_NAMES = {"gemini-cli": "antigravity"}',),
	"INSTRUCTIONS.md": ("The name `gemini-cli` in a saved setting or in `--provider` means `antigravity`",),
	"session-master-kit/smk/install/retired.py": ('"templates/hooks.gemini-cli.example.json":',),
}


def hits():
	"""Return "file:line: text" of every unexpected mention of the retired program in the kit (the changelog keeps history)."""
	out = []
	files = [n for n in os.listdir(SRC) if n.endswith((".md", ".json", ".toml", ".sh", ".bat")) and n != "CHANGELOG.md"]
	for top in ("session-master-kit", "examples", "docs", "benchmark"):
		for folder, dirs, names in os.walk(os.path.join(SRC, top)):
			dirs[:] = [d for d in dirs if d not in ("__pycache__", "plugins")]
			files += [os.path.relpath(os.path.join(folder, n), SRC) for n in names if not n.endswith((".pyc", ".png", ".jpg", ".gif"))]
	for rel in files:
		key = rel.replace(os.sep, "/")
		with open(os.path.join(SRC, rel), encoding="utf-8", errors="replace") as f:
			for n, line in enumerate(f, 1):
				if OLD.search(line) and not any(a in line for a in ALLOWED.get(key, ())):
					out.append("%s:%d: %s" % (key, n, line.strip()[:160]))
	return out


found = hits()
ok(not found, "no mention of the retired program outside the compatibility place", "\n".join(found[:40]))

PR = os.path.join(T, "proj")
shutil.copytree(SRC, PR, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
HOME = os.path.join(T, "home")
BIN = os.path.join(T, "bin")
os.makedirs(HOME)
os.makedirs(BIN)
for name in ("agy", "gemini"):
	path = os.path.join(BIN, name + (".cmd" if os.name == "nt" else ""))
	with open(path, "w") as f:
		f.write("@exit /b 0\n" if os.name == "nt" else "#!/bin/sh\nexit 0\n")
	os.chmod(path, 0o755)
ENV = dict(os.environ, HOME=HOME, USERPROFILE=HOME, PATH=BIN + os.pathsep + os.environ.get("PATH", ""), PYTHONDONTWRITEBYTECODE="1")
for key in ("GEMINI_HOME", "AGY_BIN"):
	ENV.pop(key, None)


def run(code):
	"""Run CODE with the registry of the copy as P in a fresh interpreter; return the parsed JSON it prints."""
	res = subprocess.run([sys.executable, "-I", "-c",
		"import sys, json\nsys.path.insert(0, sys.argv[1])\nimport kit_loader\nP = kit_loader.providers(sys.argv[1])\n" + code,
		os.path.join(PR, "session-master-kit")], capture_output=True, env=ENV, timeout=300, text=True, encoding="utf-8", errors="replace")
	if res.returncode:
		ok(False, "registry code runs", res.stderr[-800:])
		sys.exit(1)
	return json.loads(res.stdout)


got = run("g = P.get_provider('gemini')\nprint(json.dumps(dict(canon=[P.canonical_provider(n) for n in ('gemini-cli', ' Gemini-CLI ', 'agy', 'antigravity')],"
          " helper=g.HELPER_CLI, hosts=sorted(g.HOOK_TEMPLATE_HOSTS), bins=list(g.BINS), hook=g.hook_file('antigravity'), skill=g.SKILL_PATH,"
          " sub=g.SUBAGENT_CLI, gemini_only=[g.detect_cmd('gemini', [], 'gemini'), g.detect_cmd('node', ['/x/@google/gemini-cli/i.js'], 'i')],"
          " agy=g.detect_cmd('agy', [], 'agy'))))")
ok(got["canon"] == ["gemini"] * 4, "the old name and both new names mean the gemini provider", got["canon"])
ok(got["helper"] == {"bins": ["agy"], "model": "", "model_flag": ["--model"], "argv": ["-p", "{prompt}"]}, "helper ask runs agy -p", got["helper"])
ok(got["hosts"] == ["antigravity"] and got["bins"] == ["agy", "antigravity"], "one hook host and no gemini program", got)
ok(got["hook"] == ".agents/hooks.json" and got["skill"].startswith(".agents/skills/"), "hooks and skill in the folder agy reads", got)
ok(got["sub"].endswith(" -p") and "agy" in got["sub"] and got["agy"] and got["gemini_only"] == [False, False], "only agy counts as the program", got)

PROJECT = os.path.join(T, "old-install")
os.makedirs(os.path.join(PROJECT, ".gemini"))
SETTINGS = os.path.join(PROJECT, ".gemini", "settings.json")
BEFORE = '{"model": {"compressionThreshold": 0.3}, "hooks": {}}\n'
with open(SETTINGS, "w") as f:
	f.write(BEFORE)
res = subprocess.run([sys.executable, "-I", os.path.join(PR, "session-master-kit", "installer.py"), "setup", PROJECT, "--provider", "gemini-cli", "--yes"],
	capture_output=True, env=ENV, timeout=450, text=True, encoding="utf-8", errors="replace")
ok(res.returncode == 0 and "Hook hosts: antigravity" in res.stdout, "setup reads --provider gemini-cli as antigravity", res.stdout[-600:] + res.stderr[-600:])
ok(os.path.isfile(os.path.join(PROJECT, ".agents", "hooks.json")), "setup writes the agy hooks")
with open(SETTINGS) as f:
	ok(f.read() == BEFORE, "the older .gemini/settings.json is left as it is")

res = subprocess.run([sys.executable, "-I", os.path.join(PR, "session-master-kit", "master.py"), "context-tune", "--apply-gemini", "--dry-run"],
	cwd=PR, capture_output=True, env=ENV, timeout=300, text=True, encoding="utf-8", errors="replace")
ok(res.returncode == 2 and "unknown option" in res.stderr, "context-tune has no --apply-gemini", res.stderr[-300:])

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
