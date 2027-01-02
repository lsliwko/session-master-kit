#!/usr/bin/env python3
"""Check the .smk backup and file index check, its warning, its Apply button and the command, with fake tmutil, mdfind and attrib."""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

if os.name == "nt":
	print("SKIP fake system programs are shell scripts")
	sys.exit(0)

case = tkit.temp_project("backup-exclude-")
root = Path(case.proj).resolve()
kit = tkit.copy_kit(root / "session-master-kit")
ok = tkit.ok
bin_dir = root / "bin"
bin_dir.mkdir()
log, excluded, found = root / "calls.log", root / "excluded", root / "found"
real_path = os.environ["PATH"]
os.environ["PATH"] = str(bin_dir)	# before any import or run: no real tmutil, mdfind or attrib can be reached
for name in ("SMK_NO_TOOL_HINTS", "CI"):
	os.environ.pop(name, None)


def script(name, body):
	path = bin_dir / name
	path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
	path.chmod(0o755)


TMUTIL = '''echo "tmutil $*" >> "%(log)s"
verb="$1"; shift
for p in "$@"; do
	case "$verb" in
	isexcluded) if /usr/bin/grep -qxF "$p" "%(excluded)s"; then echo "[Excluded]    $p"; else echo "[Included]    $p"; fi;;
	addexclusion) if [ -f "%(excluded)s.fail" ]; then echo "tmutil: refused" >&2; exit 5; fi; echo "$p" >> "%(excluded)s";;
	esac
done
''' % dict(log=log, excluded=excluded)
MDFIND = 'echo "mdfind $*" >> "%s"\n/bin/cat "%s"\n' % (log, found)
ATTRIB = '''echo "attrib $*" >> "%(log)s"
if [ "$1" = "+I" ]; then
	if [ -n "$3" ] && [ -f "%(excluded)s.fail" ]; then echo "Access denied"; exit 1; fi
	echo "$2 $3 $4" | /usr/bin/sed 's/ *$//' >> "%(excluded)s"; exit 0
fi
if /usr/bin/grep -qxF "$1" "%(excluded)s"; then echo "           I    $1"; else echo "                $1"; fi
''' % dict(log=log, excluded=excluded)


def reset(*programs):
	for path in bin_dir.iterdir():
		path.unlink()
	for name in programs:
		script(name, dict(tmutil=TMUTIL, mdfind=MDFIND, attrib=ATTRIB, updatedb="", balooctl="echo no\n", tracker3="")[name])
	log.write_text("")
	excluded.write_text("")
	found.write_text("0\n")
	Path(str(excluded) + ".fail").unlink(missing_ok=True)


smk = root / ".smk"
smk.mkdir(exist_ok=True)

# The command, run as a user does. It runs on the real system name, so an editor folder makes "open" on every system; tmutil on macOS only.
reset("tmutil", "mdfind")
mac = sys.platform == "darwin"


def command(*argv):
	return subprocess.run([sys.executable, "-I", str(kit / argv[0]), *argv[1:]], capture_output=True, text=True, cwd=root, timeout=300)


(root / ".idea").mkdir()
run = command("master.py", "exclude-check")
ok(run.returncode == 1 and "editor settings of home" in run.stdout, "open: exit 1", (run.returncode, run.stdout, run.stderr))
ok(not mac or ("tmutil addexclusion" in run.stdout and str(smk) in run.stdout), "macOS: the command", run.stdout)
ok("addexclusion" not in log.read_text(), "the check excludes nothing", log.read_text())
run = command("kit_cli.py", "exclude-check", "--dir", str(root))
ok(run.returncode == 1 and "editor settings of home" in run.stdout, "kit_cli: the same check", (run.returncode, run.stdout, run.stderr))
(root / ".idea").rmdir()
excluded.write_text(str(smk) + "\n")
run = command("master.py", "exclude-check")
ok(run.returncode == 0, "excluded, nothing indexed, no editor: exit 0", (run.returncode, run.stdout, run.stderr))

sys.path.insert(0, str(kit))
_KL = type(sys)("smk_kit_loader")
_KL.__file__ = str(kit / "kit_loader.py")
exec(compile((kit / "kit_loader.py").read_bytes(), _KL.__file__, "exec"), _KL.__dict__)
sys.modules["smk_kit_loader"] = _KL
_KL.install()
from smk.base import flat, platform_compat
flat.KL, flat.KIT = _KL, str(kit)
flat.MASTER = types.SimpleNamespace()
from smk.dashboard import api_actions, api_core, backup_notice, shared, tool_notice
from smk.upkeep import backup_index

config, posts = {}, []
shared.M = types.SimpleNamespace(CONFIG=config, post=lambda sender, text, **kw: posts.append((sender, text, kw)))
shared.PC = platform_compat


def fresh(platform="darwin", *programs):
	reset(*programs)
	backup_index.PLATFORM = platform
	backup_index.UPDATEDB = str(root / "updatedb.conf")
	backup_notice.forget()
	config.clear()
	posts.clear()


def settled():
	"""The warning after the background check ended."""
	backup_notice.warning()
	ok(backup_notice.wait(150), "the check ended")
	return backup_notice.warning()


# macOS: what is warned about.
fresh("darwin", "tmutil", "mdfind")
began = log.read_text()
ok(backup_notice.warning() is None, "the first page load does not wait")
w = settled()
ok(w and w["apply"] and w["command"] == "tmutil addexclusion %s" % smk, "one command for the folder", w)
ok("not in the backup" in w["text"], "says that an excluded folder is not in the backup", w["text"])
ok(not any("Spotlight" in line for line in w["lines"]), "nothing found by Spotlight: no Spotlight warning", w["lines"])
ok("mdfind -onlyin %s -count" % smk in log.read_text(), "Spotlight is looked at", log.read_text())
log.write_text("")
backup_notice.warning(), backup_notice.warning()
backup_notice.wait(150)
ok(log.read_text() == "", "the result is kept", log.read_text())
fresh("darwin", "tmutil", "mdfind")
found.write_text("7\n")
excluded.write_text(str(smk) + "\n")
w = settled()
ok(w and not w["apply"] and not w["command"] and any("Spotlight" in line and "7" in line for line in w["lines"]), "Spotlight finds files", w)
fresh("darwin")
ok(settled() is None, "no tmutil and no mdfind: nothing is claimed")

# A new .smk is seen at once, and nothing is excluded without a click.
fresh("darwin", "tmutil", "mdfind")
excluded.write_text(str(smk) + "\n")
ok(settled() is None, "all excluded")
old_folders = backup_index.folders
second = root / "other" / ".smk"
second.mkdir(parents=True)
backup_index.folders = lambda: [("home", str(smk)), ("other", str(second))]
w = settled()
ok(w and str(second) in w["command"] and str(smk) not in w["command"], "the new folder only", w)
ok("addexclusion" not in log.read_text(), "not excluded without a click")
backup_index.folders = old_folders

# Apply.
page = types.SimpleNamespace(headers={"Host": "127.0.0.1:1", "Origin": "http://127.0.0.1:1"})


def send(fn, **body):
	try:
		return fn(dict(server_id="S1"), dict({"server_id": "S1", "tool": "smk-exclude"}, **body), handler=page)
	except api_core.ApiError as ex:
		return ex.status, ex.message


preview, apply = api_actions.post_tools_preview, api_actions.post_tools_apply


def done():
	ok(backup_notice.wait(150), "the run ended")
	return send(preview)[1]["last"]


fresh("darwin", "tmutil", "mdfind")
rc, plan = send(preview)
ok(rc == 200 and plan["command"] == "tmutil addexclusion %s" % smk and "addexclusion" not in log.read_text(), "the preview runs nothing", (rc, plan))
ok(send(apply, token="0")[0] == 409 and "addexclusion" not in log.read_text(), "a wrong token runs nothing")
ok(send(preview, command="rm")[0] == 400, "no command from the page")
ok(send(apply, token=plan["token"])[0] == 200, "apply")
last = done()
ok(last["exit_code"] == 0 and excluded.read_text() == str(smk) + "\n", "excluded", (last, excluded.read_text()))
ok(backup_notice.warning() is None, "checked again, the warning is gone", backup_notice.warning())
backup_notice.forget()
ok(send(preview)[0] == 409, "nothing open: refused")

fresh("darwin", "tmutil", "mdfind")
Path(str(excluded) + ".fail").write_text("")
rc, plan = send(preview)
send(apply, token=plan["token"])
last = done()
ok(last["exit_code"] == 5 and "refused" in last["output"] and backup_notice.warning(), "failed run: the warning stays", last)

# Windows: the attribute "not content indexed".
fresh("win32", "attrib")
w = settled()
ok(w and w["apply"] and w["command"].startswith("attrib +I ") and w["command"].endswith("/S /D && attrib +I %s" % smk), "attrib for contents and folder", w)
ok(any("File History" in line for line in w["lines"]), "File History hint", w["lines"])
rc, plan = send(preview)
send(apply, token=plan["token"])
ok(done()["exit_code"] == 0 and backup_notice.warning() is None, "attribute set, the warning is gone", log.read_text())
ok(excluded.read_text().splitlines() == ["%s/* /S /D" % smk, str(smk)], "the contents are marked before the folder", excluded.read_text())
fresh("win32", "attrib")
Path(str(excluded) + ".fail").write_text("")
rc, plan = send(preview)
send(apply, token=plan["token"])
w = done()
ok(w["exit_code"] == 1 and (backup_notice.warning() or {}).get("apply") and send(preview)[1]["token"], "contents not marked: warning and Apply stay", w)

# A folder that became a link after the preview; answers that cannot be used.
fresh("win32", "attrib")
rc, plan = send(preview)
own_folders = backup_index.folders
asked = []
backup_index.folders = lambda: asked.append(1) or (own_folders() if len(asked) < 3 else [])
send(apply, token=plan["token"])
backup_notice.wait(150)
backup_index.folders = own_folders
ok(backup_notice._job["exit_code"] == 1 and excluded.read_text() == "", "a folder that is gone or a link at the run is not touched", backup_notice._job)
smk.rename(root / "far")
smk.symlink_to(root / "far")
ok(backup_index.folders() == [], "a .smk behind a link is not looked at", backup_index.folders())
smk.unlink()
(root / "far").rename(smk)
fresh("darwin", "tmutil", "mdfind")
script("tmutil", "exit 3\n")
script("mdfind", "echo busy\n")
got = backup_index.check()
ok(len(got["unknown"]) == 2 and backup_index.exclude_check() == 1, "no usable answer: not checked, exit 1", got)

# Two clicks at once run the command once; the polls of the page do not check again.
fresh("darwin", "tmutil", "mdfind")
rc, plan = send(preview)
answers = []
clicks = [threading.Thread(target=lambda: answers.append(send(apply, token=plan["token"])[0])) for _ in range(2)]
for click in clicks:
	click.start()
for click in clicks:
	click.join()
backup_notice.wait(150)
ok(sorted(answers) == [200, 409] and log.read_text().count("addexclusion") == 1, "two clicks, one run", (answers, log.read_text()))
log.write_text("")
send(preview), send(preview)
ok(log.read_text() == "", "a poll takes the saved result", log.read_text())

# Linux: hints only, nothing run.
fresh("linux", "updatedb", "balooctl", "tracker3")
(root / "updatedb.conf").write_text('PRUNENAMES=".git .hg"\nPRUNEPATHS="/not-here"\n')
w = settled()
ok(w and not w["apply"] and w["command"] == "sudoedit %s" % (root / "updatedb.conf") and any("PRUNENAMES" in s for s in w["lines"]), "updatedb hint", w)
ok(send(preview)[0] == 409, "Linux: nothing is run")
(root / "updatedb.conf").write_text('PRUNEPATHS="/tmp %s"\n' % root)
backup_notice.forget()
ok(settled() is None, "a pruned folder above: no warning")
(root / "updatedb.conf").write_text('PRUNENAMES=".git .smk"\n')
backup_notice.forget()
ok(settled() is None, "pruned: no warning")

# Editors: one item per project and state for the master.
fresh("darwin")


def editors():
	return backup_index.check()["editors"]


vscode = root / ".vscode"
vscode.mkdir()
ok(editors() == {"home": ["VS Code family"]}, "editor without settings", editors())
(vscode / "settings.json").write_text('{\n // comment, "http://x"\n "files.watcherExclude": {"**/.smk/**": true},\n}\n')
ok(editors() == {"home": ["VS Code family"]}, "watched only is not enough")
(vscode / "settings.json").write_text('{"files.watcherExclude": {"**/.smk/**": true}, "search.exclude": {"**/.smk": true},}\n')
ok(editors() == {}, "excluded", editors())
for part in ("**/.smk-old/**", "**/.smk/db/**"):
	(vscode / "settings.json").write_text('{"files.watcherExclude": {"%s": true}, "search.exclude": {"**/.smk": true}}' % part)
	ok(editors() == {"home": ["VS Code family"]}, "%s is not all of .smk" % part, editors())
(vscode / "settings.json").unlink()
vscode.rmdir()
ws = root / "p.code-workspace"
ws.write_text('{"folders": [], "settings": {"files.watcherExclude": {"**/.smk/**": true}, "files.exclude": {"**/.smk": true}}}')
ok(editors() == {}, "workspace file", editors())
(root / "q.code-workspace").write_text('{"folders": []}')
ok(editors() == {"home": ["VS Code family"]}, "another workspace file without the setting", editors())
(root / "q.code-workspace").unlink()
ws.unlink()
# Java: its own list; a workspace file of another project counts for the folders it names.
from smk.upkeep import disk_use
other = root / "elsewhere"
other.mkdir()
(other / "pom.xml").write_text("")
ws = other / "o.code-workspace"
named = '{"folders": [{"path": ".."}], "settings": {"files.watcherExclude": {"**/.smk/**": true}, "search.exclude": {"**/.smk": true}%s}}'
ws.write_text(named % "")
own_projects, disk_use._projects = disk_use._projects, lambda: {"home": str(root), "other": str(other)}
backup_notice.forget()
w = settled()
ok(w and w["editors"] == ["home: VS Code family does not skip .smk; missing: java.import.exclusions, java.project.resourceFilters"], "Java lists missing", w)
posts.clear()
ok(send(api_actions.post_skip_smk)[0] == 201 and len(posts) == 1 and w["editors"][0] in posts[0][1], "one request to the master", posts)
ws.write_text(named % ', "java.import.exclusions": ["**/.smk/**"], "java.project.resourceFilters": ["node_modules", "\\\\.smk"]')
ok(editors() == {}, "the workspace file of another project counts", editors())
ok(send(api_actions.post_skip_smk)[0] == 409, "nothing to ask: refused")
disk_use._projects = own_projects
ws.unlink()
posts.clear()
(root / ".idea").mkdir()
ok(editors() == {"home": ["JetBrains"]}, "JetBrains")
(root / ".idea" / "p.iml").write_text('<content url="file://$MODULE_DIR$"><excludeFolder url="file://$MODULE_DIR$/.smk" /></content>')
ok(editors() == {}, "excluded folder in the module", editors())
(root / ".idea" / "p.iml").unlink()
(root / ".zed").mkdir()
(root / "p.sublime-project").write_text('{"folders": [{"path": "."}]}')
ok(editors() == {"home": ["JetBrains", "Zed", "Sublime Text"]}, "more editors", editors())

settled()
backup_notice.forget()
settled()
ok(len(posts) == 1 and posts[0][0] == "dashboard" and "editor settings of home" in posts[0][1], "one item, once", posts)
ok("files.watcherExclude" not in posts[0][1] and "excluded folder" in posts[0][1], "help for the editors it uses", posts[0][1])
(root / ".zed").rmdir()
backup_notice.forget()
settled()
ok(len(posts) == 2, "a new state is told again", posts)

# Silenced.
for label, setup in (("all hints off", False), ("ignored", {"ignore": ["smk-exclude"]})):
	fresh("darwin", "tmutil", "mdfind")
	config["tool_hints"] = setup
	ok(settled() is None and send(preview)[0] == 409 and log.read_text() == "" and posts == [], label)
# Compression: one Apply flow with simulated NTFS and Btrfs answers.
from unittest.mock import patch
from smk.dashboard import compression_notice

agents = smk / "agents"
agents.mkdir()
with patch.object(compression_notice, "_btrfs_flags", return_value=({"compress-force=zstd"}, 0x400)):
	ok(compression_notice._linux(str(agents), "btrfs") == ("", []), "Btrfs forced compression offers no Apply")
for platform, command in (("win32", ["compact", "/c", str(agents)]),
                          ("linux", ["btrfs", "property", "set", str(agents), "compression", "zstd"])):
	fresh(platform)
	calls = []
	with patch.object(compression_notice, "PLATFORM", platform), \
	        patch.object(compression_notice, "_ntfs", lambda path: bool(calls)), \
	        patch.object(compression_notice, "_compact", lambda: "compact"), \
	        patch.object(compression_notice, "_btrfs_flags", lambda path: (set(), 0)), \
	        patch.object(compression_notice.shutil, "which", lambda name, **kw: name), \
	        patch.object(backup_index, "output", lambda argv: (0, "compression=zstd" if calls else "")), \
	        patch.object(tool_notice, "_run", lambda argv, path: (calls.append(argv) or 0, "")):
		backup_notice.compression_hint()
		backup_notice.wait(150)
		hint = backup_notice.compression_hint()
		status, plan = send(preview, tool="smk-compress")
		ok(hint and hint["apply"] and status == 200 and plan["command"] == " ".join(command) and not calls, platform + ": preview only", plan)
		ok(send(apply, tool="smk-compress", token=plan["token"])[0] == 200, platform + ": Apply")
		backup_notice.wait(150)
		last = send(preview, tool="smk-compress")[1]["last"]
		ok(calls == [command] and last["exit_code"] == 0 and not backup_notice.compression_hint(), platform + ": exact command and checked again", last)

fresh("darwin", "tmutil", "mdfind")
os.environ["SMK_NO_TOOL_HINTS"] = "1"
ok(settled() is None and log.read_text() == "", "off in tests and headless runs")
os.environ["PATH"] = real_path
sys.exit(bool(tkit.failures()))
