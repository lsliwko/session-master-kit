"""macOS: local time in a forked hook child costs no more than in its parent (CPU time, not wall time)."""
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

if sys.platform != "darwin":
	print("SKIP: the cost exists only on macOS")
	sys.exit(0)
ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402
from smk.base import flat  # noqa: E402
flat.KL, flat.KIT = kit_loader, KIT	# as the entry files set them
from smk.dashboard import hook_api  # noqa: E402

with tempfile.TemporaryDirectory() as state, mock.patch.object(hook_api.shared, "M", SimpleNamespace(STATE=state, PROJECT=state, CONFIG={}), create=True), \
     mock.patch.object(hook_api.subprocess, "Popen") as popen:
	hook_api._zygote(dict(os.environ))["ctrl"].close()
	start = popen.call_args.kwargs["env"].get("TZ")
base = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}	# never the whole environment: failures print it

CHILD = '''
import os, socket, sys, time
sys.path.insert(0, sys.argv[1])
from smk.base import timefmt
from smk.hooks import served
def run_here(kit, name, stdin, args=()):
	t = time.process_time()
	for i in range(2000):
		timefmt.parse_local("2026-%02d-11 10:00" % (i % 12 + 1))
	return 0, str((time.process_time() - t) / 2000 * 1e6).encode(), b""
served.run_here = run_here
mine, theirs = socket.socketpair()
if os.fork() == 0:
	mine.close()
	served._child(theirs, sys.argv[1])
theirs.close()
served.recv_msg(mine)
served.send_msg(mine, {"env": {k: v for k, v in os.environ.items() if k != "TZ"}, "cwd": sys.argv[1], "name": "x", "stdin": ""})
sys.stdout.write(served.recv_msg(mine)["out"])
'''
us = float(subprocess.run([sys.executable, "-I", "-c", CHILD, KIT], env=dict(base, **({"TZ": start} if start else {})), capture_output=True, text=True,
                          timeout=300, check=True).stdout)
tkit.ok(us < 20, "a local time reading in a forked hook child takes %.1f us of CPU (limit 20)" % us)
sys.exit(1 if tkit.failures() else 0)
