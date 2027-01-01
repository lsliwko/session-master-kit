"""Commands that only read list each status folder once: no file check per candidate of every old agent, the same answers as the file system.

Temporary home with two added projects; no live providers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
SKIP = shutil.ignore_patterns("plugins", "briefs", "__pycache__", ".state", "session-master*.json")
AGENTS = 500

# runs master.py with ARGV and prints the number of os.stat and os.lstat calls to stderr
COUNT = r'''
import os, runpy, sys
calls = [0]
def counted(real):
	def call(*args, **kw):
		calls[0] += 1
		return real(*args, **kw)
	return call
os.stat, os.lstat = counted(os.stat), counted(os.lstat)
script = sys.argv[1]
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(script))
try:
	runpy.run_path(script, run_name="__main__")
finally:
	print("CALLS", calls[0], file=sys.stderr)
'''

# asks the listing helpers in the kit of the fixture, inside and outside reads(files=True), and prints what differs from the file system
PROBE = r'''
import json, os, runpy, sys
script, folder, cases = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
sys.path.insert(0, os.path.dirname(script))
sys.argv = [script, "help"]
try:
	runpy.run_path(script, run_name="__main__")
except SystemExit:
	pass
from smk.agents import status_files as s
from smk.base import once
def differences():
	out = []
	for case in cases:
		path = folder + os.sep + case
		for link, real in ((False, os.path.isfile), (True, os.path.lexists)):
			if once.isfile(path, link=link) != real(path):
				out.append([case, link])
	return out
result = {"outside": differences()}
with once.reads(files=True):
	result["inside"] = differences()
	result["again"] = differences()
	with once.reads(files=True):
		pass
	new = folder + os.sep + "late.md"
	open(new, "w").close()
	result["kept"] = once.isfile(new)	# listed before the file appeared
result["after"] = once.isfile(new)
with once.reads(files=True):
	result["next"] = once.isfile(new)
	os.remove(new)
result["gone"] = once.isfile(new)
with once.reads(files=True):
	result["listed gone"] = once.isfile(new)
# a report collected from a copy is found at once, also when its folder was listed before
copy, rel = folder + os.sep + "copy", "docs/agent-status/collected.md"
os.makedirs(copy + "/docs/agent-status")
with open(copy + "/" + rel, "w") as f:
	f.write("- started\nSTATUS: DONE\n")
dst = os.path.join(s.home.REPO, "docs", "agent-status", "collected.md")
with once.reads(files=True):
	result["collected"] = [once.isfile(dst), s.collect_status("collected", copy, rel), once.isfile(dst)]
print("RESULT", json.dumps(result), file=sys.stderr)
'''


class Listings(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		tmp = tempfile.TemporaryDirectory()
		cls.addClassCleanup(tmp.cleanup)
		root = Path(tmp.name).resolve()
		cls.home, cls.state, user = root / "home", root / "state", root / "user"
		projects = {key: root / key for key in ("alpha", "beta")}
		for folder in (cls.home, cls.state, user, *projects.values()):
			(folder / "docs" / "agent-status").mkdir(parents=True)
		cls.kit = cls.home / "session-master-kit"
		shutil.copytree(KIT, cls.kit, ignore=SKIP)
		(cls.kit / "session-master-config.json").write_text(json.dumps({"project_name": "Home", "projects": {
			key: {"folder": str(folder)} for key, folder in projects.items()}}), encoding="utf-8")
		cls.env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE", "AGENT_ROOT"))}
		cls.env.update(HOME=str(user), USERPROFILE=str(user), SESSION_MASTER_DIR=str(cls.state), SESSION_MASTER_SERVER="off",
		               MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1")
		added = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 90000))
		rows = []
		for n in range(AGENTS):
			name, key = "old%d" % n, ("home", "alpha", "beta")[n % 3]
			folder = (projects.get(key) or cls.home) / "docs" / "agent-status"
			if n % 2:
				folder = folder / "archive" / "2026-11"
				folder.mkdir(parents=True, exist_ok=True)
			(folder / (name + ".md")).write_text("- started\nSTATUS: DONE\n", encoding="utf-8")
			rows.append(dict(kind="agent", agent=name, status="docs/agent-status/%s.md" % name, project_id=key, owner="fixture", what=name,
			                 added=added, ended=added, done=True, reported=added))
		(cls.state / "procs.json").write_text(json.dumps(rows), encoding="utf-8")

	def run_code(self, code, *args):
		done = subprocess.run([sys.executable, "-I", "-c", code, str(self.kit / "master.py"), *args], cwd=self.home, env=self.env,
		                      capture_output=True, text=True, timeout=600)
		self.assertEqual(done.returncode, 0, done.stderr[-2000:])
		return done

	def test_no_check_per_candidate_file(self):
		done = self.run_code(COUNT, "status-all")
		calls = int(done.stderr.split("CALLS")[-1])
		self.assertLess(calls, AGENTS * 8, "file checks of status-all with %d old agents" % AGENTS)

	def test_long_ended_agents_are_left_out(self):
		status = self.home / "docs" / "agent-status" / "gone.md"
		status.write_text("STATUS: FAILED broke\n", encoding="utf-8")
		os.utime(status, (time.time() - 4 * 86400,) * 2)
		procs = self.state / "procs.json"
		kept = procs.read_text(encoding="utf-8")
		self.addCleanup(procs.write_text, kept, encoding="utf-8")
		procs.write_text(json.dumps(json.loads(kept) + [dict(kind="agent", agent="gone", status="docs/agent-status/gone.md", project_id="home",
		                                                     owner="fixture", what="gone", added="2020-01-01 00:00:00")]), encoding="utf-8")
		self.assertNotIn("gone FAILED", self.run_code(COUNT, "status-all").stdout)
		self.assertIn("gone FAILED", self.run_code(COUNT, "status-all", "--full").stdout)

	def test_answers_of_the_file_system(self):
		folder = self.state.parent / "probe"
		(folder / "sub").mkdir(parents=True)
		(folder / "File.md").write_text("x", encoding="utf-8")
		(folder / unicodedata.normalize("NFC", "Zoë.md")).write_text("x", encoding="utf-8")
		try:
			os.symlink(folder / "File.md", folder / "link.md")
			os.symlink(folder / "sub", folder / "dirlink.md")
			os.symlink(folder / "nowhere", folder / "broken.md")
		except OSError:
			pass	# no right to make links: those names are just missing
		cases = ["File.md", "file.md", "FILE.MD", "sub", "none.md", "link.md", "LINK.md", "dirlink.md", "broken.md",
		         unicodedata.normalize("NFD", "Zoë.md"), "none/File.md", "File.md/x", "File.md/", "sub/.", "sub/..", "x" * 300]
		done = self.run_code(PROBE, str(folder), json.dumps(cases))
		got = json.loads(done.stderr.split("RESULT ")[-1])
		self.assertEqual({k: got[k] for k in ("outside", "inside", "again")}, {"outside": [], "inside": [], "again": []})
		self.assertEqual([got[k] for k in ("kept", "after", "next", "gone", "listed gone")], [False, True, True, False, False])
		self.assertEqual(got["collected"], [False, True, True])


if __name__ == "__main__":
	unittest.main()
