"""Hook calls between the launchers, the SMK server and its hook process: the table of hook names, which of them are guards, the
request body, the messages and the hook log. Used by smk/hooks/served.py, smk/dashboard/hook_api.py, hook_client.py and the installer."""
import json
import os
import struct
import time

from smk.base import platform_compat as PC

# NAME -> (script of the kit folder, its arguments). master.py hooks run through master._run_hook, the others as their script.
HOOKS = {
	"hook": ("master.py", ("hook",)), "agent-hook": ("master.py", ("agent-hook",)), "stop-hook": ("master.py", ("stop-hook",)),
	"prompt-hook": ("master.py", ("prompt-hook",)), "post-hook": ("master.py", ("post-hook",)),
	"session-hook": ("master.py", ("session-hook",)), "event-hook": ("master.py", ("event-hook",)),
	"write-gate": ("write-gate-hook.py", ()), "agent-brief": ("agent-brief-hook.py", ()), "main-context": ("main-context-hook.py", ()),
	"context-cap": ("context-cap-hook.py", ()), "reread-guard": ("reread-guard-hook.py", ()), "codex-patch": ("codex-patch-hook.py", ()),
	"statusline": ("statusline.py", ()), "feedback-stop": ("feedback-ledger.py", ("stop-hook",)),
}
# Guards can deny a tool call: without the server they run here, in the caller's process, so nothing passes unchecked.
GUARDS = frozenset(("hook", "write-gate", "agent-brief", "codex-patch"))
# The safety checks (git and write protection): a call is refused when one of them cannot run. hook.sh, hook.cmd and hook_client.py
# hold the same names.
SAFETY = frozenset(("hook", "write-gate", "codex-patch"))
# Hooks whose records are kept: without the server their input waits in the waiting folder (the others only answer the host;
# the answer of a Stop hook is worthless later, so it is not kept).
QUEUED = frozenset(("agent-hook", "prompt-hook", "post-hook", "session-hook", "event-hook"))
NAME_HEADER = "X-SMK-Hook-Name"	# renamed with the body format: a launcher and a server of different formats get a 400 and check locally
SEPARATOR = b"\x1e"	# body of a hook call: stdin bytes, this byte, then the output of `env -0` (JSON input never holds a raw 0x1e)

LOG = "hook-errors.log"	# the hook log of the state folder: one line per failure, LOG_BYTES then one older file (.1)
LOG_BYTES = 256 << 10


def log(state, kind, text):
	"""One line in the rotating hook log of STATE; never raises."""
	line = "%s %s pid=%d %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), kind, os.getpid(), str(text).replace("\n", " ")[:500])
	path = os.path.join(state, LOG)
	try:
		if os.path.getsize(path) > LOG_BYTES:
			PC.replace_atomic(path, path + ".1")
	except OSError:
		pass
	try:
		with open(path, "a", encoding="utf-8") as f:
			f.write(line)
	except OSError:
		pass


def join_body(stdin, env):
	"""The body of a hook call: the hook input STDIN (bytes) and the environment ENV, each NAME=VALUE ended by a zero byte."""
	return stdin + SEPARATOR + b"".join(os.fsencode("%s=%s" % item) + b"\0" for item in env.items())


def split_body(body):
	"""(stdin bytes, environment dict) of a body of join_body or hook.sh; the environment is empty when its end is missing."""
	stdin, _, rest = body.partition(SEPARATOR)
	*entries, end = rest.split(b"\0")
	env = {}
	if not end:
		for entry in entries:
			name, eq, value = os.fsdecode(entry).partition("=")
			if name and eq:
				env.setdefault(name, value)	# a name that comes twice: the first one counts, as in os.environ
	return stdin, env


def split_set(output):
	"""Environment dict from the output of `set` (hook.cmd). Empty when a value has several lines: such a line can look like another
	variable. Signs of it: a line feed without CR, a line without NAME=, a name that comes twice (hook.cmd finds a name that is not defined)."""
	try:
		text = output.decode("utf-8")
	except UnicodeDecodeError:
		text = output.decode("oem")	# the code page of cmd
	*lines, end = text.split("\r\n")
	env, seen = {}, set()
	for line in lines:
		name, eq, value = line.partition("=")
		if not name or not eq or "\n" in line or name.upper() in seen:
			return {}
		seen.add(name.upper())
		env[name] = value
	return {} if end else env


def send_msg(sock, obj):
	"""Length-prefixed JSON message."""
	data = json.dumps(obj).encode("utf-8")
	sock.sendall(struct.pack("!I", len(data)) + data)


def recv_msg(sock):
	"""One message of send_msg, or None at EOF."""
	head = _recv_exact(sock, 4)
	if head is None:
		return None
	data = _recv_exact(sock, struct.unpack("!I", head)[0])
	return None if data is None else json.loads(data.decode("utf-8"))


def _recv_exact(sock, n):
	"""N bytes from SOCK, or None at EOF."""
	buf = bytearray()
	while len(buf) < n:
		chunk = sock.recv(min(n - len(buf), 1 << 20))
		if not chunk:
			return None
		buf.extend(chunk)
	return bytes(buf)
