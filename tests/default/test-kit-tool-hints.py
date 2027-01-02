"""Check the hints for missing developer tools and their Apply button, with fake package managers in a private PATH."""
import os
from pathlib import Path
import sys
import time
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit
sys.path.pop(0)

if os.name == "nt":
	print("SKIP fake package managers are shell scripts")
	sys.exit(0)

case = tkit.temp_project("tool-hints-")
root = Path(case.proj).resolve()
kit = tkit.copy_kit(root / "session-master-kit")
ok = tkit.ok
for name in ("SMK_NO_TOOL_HINTS", "CI"):
	os.environ.pop(name, None)
sys.path.insert(0, str(kit))
_KL = type(sys)("smk_kit_loader")	# as the kit's entry scripts set it up, for the modules of the actions
_KL.__file__ = str(kit / "kit_loader.py")
exec(compile((kit / "kit_loader.py").read_bytes(), _KL.__file__, "exec"), _KL.__dict__)
sys.modules["smk_kit_loader"] = _KL
_KL.install()
from smk.base import flat, platform_compat
flat.KL, flat.KIT = _KL, str(kit)
flat.MASTER = types.SimpleNamespace()
from smk.dashboard import api_actions, api_core, shared, tool_notice

config = {}
shared.M = types.SimpleNamespace(CONFIG=config)
shared.PC = platform_compat

bin_dir, login_dir = root / "bin", root / "login-bin"
bin_dir.mkdir()
login_dir.mkdir()
log, mode, searches = root / "installs.log", root / "mode", root / "searches.log"


def script(path, body):
	"""An executable shell script."""
	path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
	path.chmod(0o755)


# The fake login shell: its PATH adds login_dir, and it counts how often it is asked.
script(root / "sh", 'echo noise from the profile\necho x >> "%s"\nprintf "\\n__SMK_PATH__%%s\\n" "%s"\n' % (searches, login_dir))
# The fake package manager: records its arguments, then does what the file `mode` says.
FAKE = '''echo "$*" >> "%(log)s"
case "$(/bin/cat "%(mode)s")" in
fail) echo "no such package" >&2; exit 3;;
slow) /bin/sleep 30;;
wait) while [ ! -f "%(mode)s.go" ]; do /bin/sleep 0.02; done;;
esac
name="$2"; [ "$name" = ripgrep ] && name=rg
printf '#!/bin/sh\\n' > "%(bin)s/$name"; /bin/chmod +x "%(bin)s/$name"; echo "installed $name"
''' % dict(log=log, mode=mode, bin=bin_dir)
os.environ["PATH"], os.environ["SHELL"] = str(bin_dir), str(root / "sh")


def reset(platform="darwin", present=(), managers=("brew",), behaviour="ok"):
	"""A fresh machine: PLATFORM with the tools PRESENT and the package MANAGERS."""
	for path in list(bin_dir.iterdir()) + list(login_dir.iterdir()):
		path.unlink()
	for name in managers:
		script(bin_dir / name, FAKE)
	for name in present:
		script(bin_dir / name, "")
	mode.write_text(behaviour)
	Path(str(mode) + ".go").unlink(missing_ok=True)
	log.write_text("")
	config.clear()
	tool_notice.PLATFORM = platform
	tool_notice._found.clear()
	tool_notice._job.clear()


def items():
	return {i["tool"]: i for i in tool_notice.hints()["items"]}


context = dict(server_id="S1")
page = types.SimpleNamespace(headers={"Host": "127.0.0.1:1", "Origin": "http://127.0.0.1:1"})


def send(fn, handler=page, **body):
	"""(status, data or error text) of the action FN."""
	try:
		return fn(context, dict({"server_id": "S1"}, **body), handler=handler)
	except api_core.ApiError as ex:
		return ex.status, ex.message


preview, apply = api_actions.post_tools_preview, api_actions.post_tools_apply


def finished():
	"""The last install, once it ended."""
	if not tool_notice._running.acquire(timeout=150):
		raise AssertionError("the install did not end")
	tool_notice._running.release()
	return tool_notice.hints()["last"]


def press(tool):
	"""Both presses of the button."""
	rc, plan = send(preview, tool=tool)
	return send(apply, tool=tool, token=plan["token"]) if rc == 200 else (rc, plan)


# Missing and present.
reset()
rows = items()
ok(sorted(rows) == ["ast-grep", "gh", "hyperfine", "rg", "ugrep"], "all five missing", rows)
ok(rows["rg"]["command"] == "brew install ripgrep" and rows["rg"]["apply"] and not rows["rg"]["url"], "macOS command and button", rows["rg"])
reset(present=("rg", "ugrep", "sg", "hyperfine", "gh"))
ok(list(items()) == ["ast-grep"], "present tools give no hint; sg is not ast-grep", items())
reset()
script(login_dir / "rg", "")
ok("rg" not in items(), "found in the PATH of the login shell")
searches.write_text("")
tool_notice._found.clear()
items(), items(), items()
ok(searches.read_text().count("x") == 1, "one search for several refreshes", searches.read_text())

# Commands of the other systems.
reset("win32", managers=("winget",))
row = items()["rg"]
ok(row["apply"] and row["command"].startswith("winget install --id BurntSushi.ripgrep.MSVC --exact "), "winget command", row)
reset("linux", managers=("apt-get",))
rows = items()
ok(rows["rg"]["command"] == "sudo apt-get install ripgrep" and not rows["rg"]["apply"] and rows["rg"]["url"], "Linux: command only", rows["rg"])
ok(not rows["ast-grep"]["command"] and rows["ast-grep"]["url"].endswith("ast-grep"), "no package: the project page", rows["ast-grep"])
ok(send(preview, tool="rg")[0] == 409 and log.read_text() == "", "Linux: nothing is run")
reset(managers=())
row = items()["ugrep"]
ok(row["command"] == "brew install ugrep" and not row["apply"] and row["url"], "no package manager: command and page, no button", row)
ok(send(preview, tool="ugrep")[0] == 409, "no package manager: refused")

# Apply.
reset()
rc, plan = send(preview, tool="rg")
ok(rc == 200 and plan["command"] == "brew install ripgrep" and log.read_text() == "", "the preview runs nothing", (rc, plan))
ok(send(preview, handler=types.SimpleNamespace(headers={"Host": "a", "Origin": "http://b"}), tool="rg")[0] == 403, "foreign origin refused")
foreign = types.SimpleNamespace(headers={"Host": "a", "Origin": "http://b"})
ok(send(apply, handler=foreign, tool="rg", token=plan["token"])[0] == 403 and log.read_text() == "", "Apply: foreign origin refused")
ok(send(apply, tool="rg", token=plan["token"], server_id="S2")[0] == 409 and log.read_text() == "", "another server's ID runs nothing")
ok(send(apply, tool="rg", token="0")[0] == 409 and log.read_text() == "", "a wrong token runs nothing")
ok(send(preview, tool="rg; id")[0] == 409 and send(preview, tool="rg", command="id")[0] == 400, "only a known tool name is taken")
ok(send(apply, tool="rg", token=plan["token"])[0] == 200, "apply starts the install")
last = finished()
ok(last["exit_code"] == 0 and last["found"] and "installed rg" in last["output"], "output and exit code", last)
ok("rg" not in items() and log.read_text() == "install ripgrep\n", "the hint is gone", log.read_text())

reset(behaviour="fail")
press("ugrep")
last = finished()
ok(last["exit_code"] == 3 and not last["found"] and "no such package" in last["output"] and "ugrep" in items(), "failed install", last)

reset(behaviour="slow")
tool_notice.LIMIT, began = 0.5, time.monotonic()
press("hyperfine")
last = finished()
ok(not last["found"] and "ran longer than" in last["output"] and time.monotonic() - began < 75, "time limit", last)
tool_notice.LIMIT = 600

reset(behaviour="wait")
rc, plan = send(preview, tool="rg")
ok(send(apply, tool="rg", token=plan["token"])[0] == 200, "first press")
rc, text = send(apply, tool="rg", token=plan["token"])
ok(rc == 409 and "already running" in text, "second press refused", (rc, text))
ok(tool_notice.hints()["last"]["running"], "shown as running")
Path(str(mode) + ".go").write_text("")
finished()
ok(log.read_text().count("install") == 1, "one run", log.read_text())

# Silenced.
reset()
config["tool_hints"] = {"ignore": ["ugrep", "rg"]}
ok(sorted(items()) == ["ast-grep", "gh", "hyperfine"] and send(preview, tool="rg")[0] == 409, "ignored tools", items())
config["tool_hints"] = False
ok(items() == {} and send(preview, tool="ast-grep")[0] == 409, "all hints off")
config.clear()
for name in ("SMK_NO_TOOL_HINTS", "CI"):
	os.environ[name] = "1"
	ok(items() == {}, "off with " + name)
	del os.environ[name]
sys.exit(bool(tkit.failures()))
