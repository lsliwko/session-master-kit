"""Exit the archive writer at each durable boundary and restart with a different CLI command."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

LIVE = "master-inbox.jsonl"
CURSOR = "master-inbox.cursor"
JAN = "master-inbox-2001-01.jsonl"
FEB = "master-inbox-2001-02.jsonl"
DAMAGED = "damaged-inbox-lines.jsonl"


def worker(kit, stop):
	"""Simulate an abrupt exit without sending a signal or querying the process table."""
	sys.path.insert(0, kit)
	import master as m
	from smk.session import inbox
	m.session_pid = lambda: 41
	m.master_blocks = lambda *a, **kw: None

	def interrupt(fn, arg):
		"""Exit after the operation on the selected file, before any subsequent write."""
		def run(*args, **kwargs):
			"""Allow the file operation to finish before exiting."""
			result = fn(*args, **kwargs)
			if Path(args[arg]).name == stop:
				os._exit(73)
			return result
		return run

	if stop == "cleanup":
		stop = LIVE + ".pending"
		os.unlink = interrupt(os.unlink, 0)
	else:
		os.replace = interrupt(os.replace, 1)
		inbox._append_at = interrupt(inbox._append_at, 0)
	m._submod("archiver").archive_state(0, ["inbox"])


def check_inbox_archive():
	"""Verify the cursor, later arrivals, identical posts, damaged bytes and two no-op retries."""
	with tempfile.TemporaryDirectory() as tmp:
		base = Path(tmp).resolve()
		script = Path(__file__).resolve()
		kit = base / "project" / "session-master-kit"
		shutil.copytree(script.parents[2] / kit.name, kit,
		                ignore=shutil.ignore_patterns("session-master*.json", "plugins", "briefs", ".state", "__pycache__"))
		env = {k: v for k, v in os.environ.items() if not k.startswith(("MASTER_", "SESSION_MASTER", "CLAUDE_"))}
		env.update(HOME=str(base), USERPROFILE=str(base), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1")
		row = b'{"ts":"2001-01-01T12:00","from":"user","text":"same"}' + b"\n"
		cut = b'{"text":"\xff'
		steps = (LIVE + ".pending", DAMAGED, JAN, FEB, LIVE + ".staged", CURSOR, LIVE, LIVE + ".offset", "cleanup")

		def run(*args):
			"""Run a fresh interpreter with only fixture paths."""
			return subprocess.run([sys.executable, "-I", *args], cwd=kit.parent, env=env, capture_output=True)

		for index, step in enumerate(steps):
			state = base / str(index)
			env["SESSION_MASTER_DIR"] = str(state)
			archive = state / "archive"
			archive.mkdir(parents=True)
			(archive / JAN).write_bytes(row.rstrip())
			live = state / LIVE
			live.write_bytes(row * 2 + row.replace(b"01-01T", b"02-01T") + row + cut)
			(state / CURSOR).write_text("3")
			result = run(str(script), str(kit), step)
			assert result.returncode == 73, (step, result.stderr)
			# A second writer can append under GUARD without loading the local kit.
			with live.open("ab") as f:
				if live.read_bytes().endswith(cut):
					f.write(b"\n")
				f.write(row)
			result = run(str(kit / "master.py"), "version")
			assert result.returncode == 0, (step, result.stderr)
			assert (state / CURSOR).read_text() == "0", step
			assert (state / (LIVE + ".offset")).read_text() == "3", step
			assert not (state / (LIVE + ".pending")).exists(), step
			assert not (state / (LIVE + ".staged")).exists(), step
			assert (archive / DAMAGED).read_bytes() == cut + b"\n", step
			assert [json.loads(line).get("inbox_id") for line in (archive / JAN).read_bytes().splitlines()] == [None, 1, 2], step
			assert json.loads((archive / FEB).read_bytes())["inbox_id"] == 3, step
			posts = [json.loads(line) for line in live.read_bytes().splitlines()]
			assert len(posts) == 3 and posts[1]["corrupt"] and posts[0]["text"] == posts[2]["text"] == "same", step

			def snapshot():
				"""Compare durable state byte for byte. Each retry records its own guard acquisition."""
				files = {p: p.read_bytes() for p in state.rglob("*") if p.is_file()}
				guard = state / "master.json.flock"
				if files.get(guard, b"").startswith(b"\0SMK1 "):
					owner = json.loads(files[guard][6:])
					assert set(owner) - {"command"} == {"pid", "lstart", "acquired"} and owner["pid"] > 0 and owner["acquired"] > 0
					files[guard] = b"\0SMK1 "
				return files

			before = snapshot()
			for _ in range(2):
				result = run(str(script), str(kit), "retry")
				assert result.returncode == 0 and snapshot() == before, (step, result.stderr)
	return "PASS", "%d abrupt exits, each followed by startup recovery and two retries" % len(steps)


CHECKS = [("inbox-archive", check_inbox_archive)]

if __name__ == "__main__":
	if len(sys.argv) == 3:
		worker(sys.argv[1], sys.argv[2])
	else:
		print(*check_inbox_archive())
