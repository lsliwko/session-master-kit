"""The hook process of the server starts in the zone UTC0, and each forked hook child formats and reads local times exactly as a fresh
process of its caller would: any zone, daylight-saving changes included."""
import json
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
sys.path.insert(0, tkit.KIT)
import kit_loader  # noqa: E402
from smk.base import flat  # noqa: E402
flat.KL, flat.KIT = kit_loader, tkit.KIT	# as the entry files set them

# Prints what a hook can see of local time.
PROBE = '''
def probe():
	import calendar, json, time
	from smk.base import timefmt
	out = [time.tzname, time.timezone, time.altzone, time.daylight]
	stamps = [-1500000000, 0, 4102444800]	# 1922, the epoch, 2100
	for month, day in ((3, 8), (3, 29), (4, 5), (9, 6), (10, 4), (10, 25), (11, 1)):	# days of daylight-saving changes in 2026
		start = calendar.timegm((2026, month, day, 0, 0, 0))
		stamps += [start + quarter * 900 - 1 for quarter in range(-60, 100, 8)]
	for ts in stamps:
		lt = time.localtime(ts)
		text = timefmt.format_local(ts)
		out.append([list(lt), lt.tm_zone, lt.tm_gmtoff, text, timefmt.format_local(ts, offset=True), time.strftime("%Z %z", lt),
		            timefmt.parse_local(text), time.mktime(lt), timefmt.parse_local(time.strftime("%Y-%m-%d %H:%M %Z", lt), "%Y-%m-%d %H:%M %Z")])
	return json.dumps(out)
'''
# The hook process as the server starts it, one forked child for a caller with the environment argv[2].
CHILD = PROBE + '''
import json, os, socket, sys
sys.path.insert(0, sys.argv[1])
from smk.hooks import served
served.run_here = lambda kit, name, stdin, args=(): (0, probe().encode(), b"")
probe()	# the hook process has used its own zone before it forks
mine, theirs = socket.socketpair()
if os.fork() == 0:
	mine.close()
	served._child(theirs, sys.argv[1])
theirs.close()
served.recv_msg(mine)
served.send_msg(mine, {"env": json.loads(sys.argv[2]), "cwd": sys.argv[1], "name": "x", "stdin": ""})
sys.stdout.write(served.recv_msg(mine)["out"])
'''
FRESH = PROBE + '''
import sys
sys.path.insert(0, sys.argv[1])
sys.stdout.write(probe())
'''
ZONES = (None, "", "UTC", "Europe/London", ":Europe/Paris", "America/Santiago", "Asia/Kolkata", "Australia/Lord_Howe",
         "EST5EDT,M3.2.0,M11.1.0")


class HookTimeZone(unittest.TestCase):
	"""Start environment of the hook process and the time of its children."""

	def start_env(self, server_env):
		"""The environment that the server with the environment SERVER_ENV gives a new hook process."""
		from smk.dashboard import hook_api
		with tempfile.TemporaryDirectory() as state, mock.patch.dict(os.environ, server_env), \
		     mock.patch.object(hook_api.shared, "M", SimpleNamespace(STATE=state, PROJECT=state, CONFIG={}), create=True), \
		     mock.patch.object(hook_api, "_Z", []), mock.patch.object(hook_api.subprocess, "Popen") as popen:
			hook_api._zygote(dict(server_env))["ctrl"].close()
		return popen.call_args.kwargs["env"]

	def test_hook_process_starts_in_utc0(self):
		"""Whatever zone the server has."""
		self.assertEqual(self.start_env({"TZ": "Asia/Tokyo"})["TZ"], "UTC0")

	@unittest.skipIf(os.name == "nt", "Windows runs every hook as a process of its own")
	def test_child_has_the_time_of_its_caller(self):
		"""Child and fresh process print the same for every zone."""
		base = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR") if k in os.environ}	# never the whole environment: failures print it
		start = self.start_env({})
		seen = set()
		for zone in ZONES:
			with self.subTest(zone=zone):
				caller = dict(base, **({} if zone is None else {"TZ": zone}))
				child = subprocess.run([sys.executable, "-I", "-c", CHILD, tkit.KIT, json.dumps(caller)], env=dict(base, TZ=start["TZ"]),
				                       capture_output=True, text=True, timeout=300).stdout
				fresh = subprocess.run([sys.executable, "-I", "-c", FRESH, tkit.KIT], env=caller, capture_output=True, text=True,
				                       timeout=300, check=True).stdout
				self.assertEqual(json.loads(child), json.loads(fresh))
				seen.add(fresh)
		self.assertGreater(len(seen), 5)	# the zones differ: the time zone database is there


if __name__ == "__main__":
	unittest.main()
