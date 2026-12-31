#!/usr/bin/env python3
"""The general tools in session-master-kit/tools/: each one on a real case in a temporary project, the list in their README and
their way through an install."""
import contextlib
import datetime
import http.server
import importlib.util
import io
import json
import os
import shutil
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit as tkit  # noqa: E402
sys.path.pop(0)

TOOLS = ("ci-logs.py", "cmd-log.py", "dedupe.py", "keep-awake.py", "move-files.py")


class InProject(unittest.TestCase):
	"""A temporary project that holds a copy of the kit folder."""

	def setUp(self):
		"""Copy the kit."""
		self.p = tkit.temp_project()
		self.proj = Path(self.p.proj).resolve()
		shutil.copytree(tkit.kit_dir(), self.proj / "session-master-kit", ignore=shutil.ignore_patterns("__pycache__"))
		self.kit = self.proj / "session-master-kit"

	def write(self, name, text):
		"""Write TEXT to NAME in the project."""
		path = self.proj / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(text.encode())
		return path

	def configure(self, settings):
		"""Write the configuration file of the project."""
		self.write("session-master-kit/session-master-config.json", json.dumps(settings))

	def tool(self, name, *args, **kw):
		"""Run a tool of the project -> (exit code, output)."""
		rc, out, err = self.p.run(str(self.kit / "tools" / name), *args, **kw)
		return rc, out + err

	def module(self, name):
		"""The tool NAME as a module."""
		spec = importlib.util.spec_from_file_location("smk_tool_" + name[:-3].replace("-", "_"), self.kit / "tools" / name)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		return module


class Listed(InProject):
	"""What the folder holds."""

	def test_every_tool_has_help_and_a_line_in_the_readme(self):
		"""The five tools and the plugin, each listed; --help ends with 0; running them adds no file to the kit."""
		folder = self.kit / "tools"
		readme = (folder / "README.md").read_text(encoding="utf-8")
		self.assertEqual(sorted(p.name for p in folder.glob("*.py")), list(TOOLS))
		for path in sorted(folder.rglob("*.py")):
			self.assertIn("`%s`" % path.relative_to(folder).as_posix(), readme)
		before = sorted(p.relative_to(folder) for p in folder.rglob("*"))
		for name in TOOLS:
			rc, out = self.tool(name, "--help")
			self.assertEqual(rc, 0, out)
			self.assertIn("usage: " + name, out)
		self.assertEqual(sorted(p.relative_to(folder) for p in folder.rglob("*")), before)


class CommandLog(InProject):
	"""cmd-log.py and the plugin cmd_log."""

	def setUp(self):
		"""Load the plugin of the tools folder."""
		super().setUp()
		self.logs = self.proj / "logs"
		self.configure({"plugins": {"files": ["session-master-kit/tools/plugins/cmd_log.py"], "cmd_log": {"folder": "logs"}}})
		self.p.env.pop("MASTER_NO_PLUGINS")

	def hook(self, command):
		"""Send one shell call through the kit's hook."""
		payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s1", "tool_use_id": "t1", "agent_type": "worker",
		           "cwd": str(self.proj), "tool_input": {"command": command}}
		rc, out, err = self.p.run(str(self.kit / "master.py"), "hook", stdin=json.dumps(payload))
		self.assertEqual(rc, 0, out + err)
		return out

	def test_logged_command_and_prompt_report(self):
		"""The hook logs the command without deciding; a prompt is logged and reported with its reason."""
		self.assertIn("no prompts logged yet", self.tool("cmd-log.py", "prompts")[1])
		self.assertNotIn("deny", self.hook("echo one && echo two"))
		rc, out = self.tool("cmd-log.py", "tail")
		self.assertEqual(rc, 0, out)
		self.assertIn("worker       echo one && echo two", out)
		prompt = {"tool_name": "Bash", "tool_input": {"command": "cd x && ls"}, "session_id": "s1"}
		self.assertEqual(self.tool("cmd-log.py", "perm", stdin=json.dumps(prompt)), (0, ""))
		write = {"tool_name": "Write", "tool_input": {"file_path": "/tmp/a", "content": "body-text"}}
		self.assertEqual(self.tool("cmd-log.py", "perm", stdin=json.dumps(write)), (0, ""))
		self.assertEqual(self.tool("cmd-log.py", "perm", stdin="not json"), (0, ""))
		self.assertNotIn("body-text", (self.logs / "prompts.jsonl").read_text(encoding="utf-8"))
		rc, out = self.tool("cmd-log.py", "prompts", "--days", "1")
		self.assertEqual(rc, 0, out)
		self.assertIn("2 prompt(s)", out)
		self.assertIn("CHAIN/PIPE: 1 prompt(s)", out)
		self.assertIn("NON-BASH", out)
		self.assertIn("why: chain/pipe/&, cd", out)
		later = (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat()
		self.assertIn("0 prompt(s)", self.tool("cmd-log.py", "prompts", "--since", later)[1])
		self.assertEqual(self.tool("cmd-log.py", "prompts", "--since", "session")[0], 2)

	def test_default_folder_is_in_the_state_folder(self):
		"""Without the setting the plugin and the tool use the same folder, outside the project."""
		self.configure({"plugins": {"files": ["session-master-kit/tools/plugins/cmd_log.py"]}})
		self.hook("echo kept")
		self.assertIn("echo kept", self.tool("cmd-log.py", "tail")[1])
		self.assertTrue(list(Path(self.p.state, "plugins", "cmd_log").glob("*.jsonl")))
		self.assertFalse(self.logs.exists())

	def test_rejected_calls_of_this_project(self):
		"""The rejected call is read from the transcripts of this project."""
		config = Path(self.p.tmp) / "claude"
		slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(self.proj))
		rows = [{"message": {"content": ["a tool_use in plain text", {"type": "tool_use", "id": "u1", "name": "Bash", "input": {"command": "rm thing"}}]}},
		        {"message": {"content": [{"type": "tool_result", "tool_use_id": "u1", "is_error": True, "content": "The user doesn't want to proceed"}]}}]
		(config / "projects" / slug).mkdir(parents=True)
		(config / "projects" / slug / "a.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
		self.p.env["CLAUDE_CONFIG_DIR"] = str(config)
		rc, out = self.tool("cmd-log.py", "rejected")
		self.assertEqual(rc, 0, out)
		self.assertIn("Bash  rm thing", out)
		self.assertIn("rejected tool calls: 1", out)


class MoveFiles(InProject):
	"""move-files.py."""

	def test_plan_apply_undo(self):
		"""A moved file takes its references with it, kit files stay byte for byte and undo puts everything back."""
		self.write("docs/a.md", "see [b](b.md) and `tools/run.py`\n")
		self.write("docs/b.md", "back to [a](a.md)\n")
		self.write("tools/run.py", "print(1)\n")
		kit_text = self.write("session-master-kit/note.md", "run `tools/run.py`\n").read_bytes()
		self.write("session-master-kit/plugins/own.py", "PATH = 'tools/run.py'\n")
		before = {p: (self.proj / p).read_bytes() for p in ("docs/a.md", "docs/b.md", "tools/run.py", "session-master-kit/plugins/own.py")}
		mapping = Path(self.p.tmp) / "map.csv"
		mapping.write_text("old,new\ndocs/b.md,docs/guides/b.md\ntools/run.py,tools/run/run.py\n", encoding="utf-8")
		state = str(Path(self.p.tmp) / "undo")
		rc, out = self.tool("move-files.py", "plan", "--map", str(mapping))
		self.assertEqual(rc, 0, out)
		self.assertIn("moves 2", out)
		self.assertEqual({p: (self.proj / p).read_bytes() for p in before}, before)
		rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", state)
		self.assertEqual(rc, 0, out)
		self.assertEqual((self.proj / "docs/a.md").read_text(), "see [b](guides/b.md) and `tools/run/run.py`\n")
		self.assertEqual((self.proj / "docs/guides/b.md").read_text(), "back to [a](../a.md)\n")
		self.assertIn("tools/run/run.py", (self.proj / "session-master-kit/plugins/own.py").read_text())
		self.assertEqual((self.proj / "session-master-kit/note.md").read_bytes(), kit_text)
		rc, out = self.tool("move-files.py", "undo", "--state", state)
		self.assertEqual(rc, 0, out)
		self.assertEqual({p: (self.proj / p).read_bytes() for p in before}, before)
		self.assertFalse((self.proj / "docs/guides").exists())

	def test_scripts_follow_their_new_place(self):
		"""Paths that a moved script computes from its own place still lead to the same files; what cannot be told is reported."""
		here = "os.path.dirname(os.path.abspath(__file__))"
		self.write("tools/run.py", 'import os\nfrom pathlib import Path\nHERE = Path(__file__).resolve().parent\nDATA = HERE / "data.txt"\n'
		           'print(HERE)\nD = %s\nE = os.path.join(D, "data.txt")\nF = os.path.join(%s, "sp", "x")\nG = os.path.join(D, "..", "other")\n' % (here, here))
		self.write("tools/run.sh", 'DIR="$(cd "$(dirname "$0")" && pwd)"\ncat "$DIR/data.txt" "$DIR/other.txt"\n')
		self.write("tools/run.mjs", 'import a from "./data.txt"\nimport b from "./gone.js"\n')
		for name in ("data.txt", "other.txt", "sp/a", "sp/b"):
			self.write("tools/" + name, "1")
		mapping, report = Path(self.p.tmp) / "map.csv", Path(self.p.tmp) / "report.csv"
		mapping.write_text("old,new\ntools/run.py,bin/x/run.py\ntools/run.sh,bin/x/run.sh\ntools/run.mjs,bin/x/run.mjs\n"
		                   "tools/sp/a,one/a\ntools/sp/b,two/b\ntools/other.txt,data/other.txt\n", encoding="utf-8")
		rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", str(Path(self.p.tmp) / "undo"), "--report", str(report))
		self.assertEqual(rc, 0, out)
		moved = self.proj / "bin/x"
		script = (moved / "run.py").read_text()
		for line in ('HERE = Path(__file__).resolve().parents[2] / "tools"\n', 'DATA = HERE / "data.txt"\n', "print(HERE)\n",
		             'E = os.path.join(D, "data.txt")\n', 'F = os.path.join(%s, "sp", "x")\n' % here):
			self.assertIn(line, script)
		self.assertEqual((moved / "run.sh").read_text(), 'DIR="$(cd "$(dirname "$0")/../../tools" && pwd)"\ncat "$DIR/data.txt" "$DIR/../data/other.txt"\n')
		self.assertEqual((moved / "run.mjs").read_text(), 'import a from "../../tools/data.txt"\nimport b from "./gone.js"\n')
		notes = report.read_text(encoding="utf-8-sig")
		self.assertIn("computed path into a split folder", notes)
		self.assertIn('path with "".."" left as it is', notes)

	def test_own_folder_that_is_split_up_stays_as_written(self):
		"""When the folder of a script is split up, the name that holds it is not rewritten."""
		source = "from pathlib import Path\nHERE = Path(__file__).resolve().parent\nprint(HERE)\n"
		self.write("tools/run.py", source)
		self.write("tools/a.txt", "1")
		mapping = Path(self.p.tmp) / "map.csv"
		mapping.write_text("old,new\ntools/run.py,bin/run.py\ntools/a.txt,tools/sub/a.txt\n", encoding="utf-8")
		rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", str(Path(self.p.tmp) / "undo"))
		self.assertEqual(rc, 0, out)
		self.assertEqual((self.proj / "bin/run.py").read_text(), source)

	def test_references_are_corrected_once_and_only_where_asked(self):
		"""A move into a subfolder is written once; --absolute-only leaves relative links; an unmoved path stays as written."""
		for name in ("lib/x.py", "tools/keep.py"):
			self.write(name, "1\n")
		root = self.proj.as_posix()
		self.write("top.md", "[x](lib/x.py) and tools/./keep.py\n")
		self.write("abs.md", "[x](lib/x.py) %s/lib/x.py\n" % root)
		mapping = Path(self.p.tmp) / "map.csv"
		mapping.write_text("old,new\nlib/x.py,lib/core/x.py\n", encoding="utf-8")
		rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", str(Path(self.p.tmp) / "undo"),
		                    "--absolute-only", "abs.md")
		self.assertEqual(rc, 0, out)
		self.assertEqual((self.proj / "top.md").read_text(), "[x](lib/core/x.py) and tools/./keep.py\n")
		self.assertEqual((self.proj / "abs.md").read_text(), "[x](lib/x.py) %s/lib/core/x.py\n" % root)

	def test_refuses_a_place_that_is_taken(self):
		"""A file cannot take the place of one that moves away in the same map: nothing changes."""
		self.write("a.txt", "a")
		self.write("b.txt", "b")
		mapping = Path(self.p.tmp) / "map.csv"
		mapping.write_text("old,new\na.txt,b.txt\nb.txt,c.txt\n", encoding="utf-8")
		rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", str(Path(self.p.tmp) / "undo"))
		self.assertNotEqual(rc, 0, out)
		self.assertIn("a new place is taken (move in two maps): b.txt", out)
		self.assertEqual([(self.proj / n).read_text() for n in ("a.txt", "b.txt")], ["a", "b"])

	def test_refuses_kit_files_and_a_state_inside(self):
		"""A map row for the kit, or one for a folder around it, changes nothing; so does a state folder inside the project."""
		mapping = Path(self.p.tmp) / "map.csv"
		for row in ("session-master-kit/VERSION,VERSION", "session-master-kit,kit"):
			mapping.write_text("old,new\n%s\n" % row, encoding="utf-8")
			rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", str(Path(self.p.tmp) / "undo"))
			self.assertNotEqual(rc, 0, out)
			self.assertIn("files of the kit", out)
			self.assertTrue((self.kit / "VERSION").is_file())
		self.write("a.txt", "x")
		mapping.write_text("old,new\na.txt,b.txt\n", encoding="utf-8")
		rc, out = self.tool("move-files.py", "apply", "--map", str(mapping), "--state", str(self.proj / "undo"))
		self.assertNotEqual(rc, 0, out)
		self.assertTrue((self.proj / "a.txt").is_file())


class Dedupe(InProject):
	"""dedupe.py."""

	def files(self):
		"""Two folders with equal and different files; the settings name one of them."""
		self.configure({"dedupe": {"folders": ["copies"], "skip": ["kept"]}})
		data = os.urandom(8192)
		paths = [self.write_bytes(n, data) for n in ("copies/a", "copies/b", "copies/kept/c")]
		other = self.write_bytes("copies/d", data[:-1] + bytes([data[-1] ^ 1]))
		for path in paths + [other]:
			os.utime(path, (1_600_000_000, 1_600_000_000))
		return data, paths, other

	def write_bytes(self, name, data):
		"""Write DATA to NAME in the project."""
		path = self.proj / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(data)
		return path

	def check(self, data, paths, other, run):
		"""Dry run changes no file; --write replaces the copy only and keeps content and time."""
		inodes = [p.stat().st_ino for p in paths]
		rc, out = run("--min-kb", "1")
		self.assertEqual(rc, 0, out)
		self.assertIn("dry run: 1 files", out)
		self.assertEqual([p.stat().st_ino for p in paths], inodes)
		rc, out = run("--min-kb", "1", "--write")
		self.assertEqual(rc, 0, out)
		self.assertIn("cloned: 1 files", out)
		self.assertEqual([p.read_bytes() for p in paths], [data] * 3)
		self.assertEqual(sum(p.stat().st_ino != i for p, i in zip(paths, inodes)), 1)
		self.assertEqual(paths[2].stat().st_ino, inodes[2])
		self.assertNotEqual(other.read_bytes(), data)
		self.assertEqual(int(paths[1].stat().st_mtime), 1_600_000_000)
		self.assertFalse(list(self.proj.rglob("*.clone-tmp")))

	def test_swap_keeps_content(self):
		"""The choice and the swap, with a copy in place of the clone call, on every system."""
		data, paths, other = self.files()
		tool = self.module("dedupe.py")

		def run(*args):
			out = io.StringIO()
			with mock.patch.object(tool, "clone", shutil.copyfile), mock.patch.object(tool.compat(), "supports_tree_clone", return_value=True), \
			     mock.patch.object(tool.sys, "path", list(sys.path)), contextlib.redirect_stdout(out):
				return tool.main(list(args)), out.getvalue()

		self.check(data, paths, other, run)

	def test_this_system(self):
		"""macOS clones for real (or says that the file system cannot), any other system says SKIP and changes nothing."""
		data, paths, _other = self.files()
		rc, out = self.tool("dedupe.py", "--min-kb", "1", "--write")
		self.assertEqual(rc, 0, out)
		self.assertIn("cloned: 1 files" if sys.platform == "darwin" and "SKIP" not in out else "SKIP:", out)
		self.assertEqual([p.read_bytes() for p in paths], [data] * 3)


def await_text(path, word, pause=None, tries=500):
	"""Wait until the file PATH, written by another process, holds WORD; False after TRIES looks."""
	pause = pause or threading.Event().wait
	for _ in range(tries):
		if path.exists() and word in path.read_text(encoding="utf-8"):
			return True
		pause(0.02)
	return False


class AwaitText(unittest.TestCase):
	def test_waits_for_a_late_and_first_empty_file(self):
		path = Path(tkit.temp_dir()) / "args"
		texts, pauses = ["", "1800\n"], []

		def pause(seconds):
			pauses.append(seconds)
			if texts:
				path.write_text(texts.pop(0), encoding="utf-8")

		self.assertTrue(await_text(path, "1800", pause))
		self.assertEqual(pauses, [0.02, 0.02])
		self.assertFalse(await_text(path, "absent", pauses.append, tries=3))


@unittest.skipIf(os.name == "nt", "a stand-in program on PATH needs a POSIX shell")
class KeepAwake(InProject):
	"""keep-awake.py with a stand-in for the system program."""

	def setUp(self):
		"""Put a stand-in first on PATH: it records its arguments and waits."""
		super().setUp()
		bin_folder = Path(self.p.tmp) / "bin"
		bin_folder.mkdir()
		self.args = Path(self.p.tmp) / "args"
		for name in ("caffeinate", "systemd-inhibit"):
			path = bin_folder / name
			path.write_text('#!/bin/sh\necho "$@" >> "%s"\nexec /bin/sleep 60\n' % self.args, encoding="utf-8")
			path.chmod(0o755)
		self.p.env["PATH"] = str(bin_folder) + os.pathsep + self.p.env["PATH"]
		self.addCleanup(self.tool, "keep-awake.py", "stop")

	def pid(self):
		"""The process id that status names."""
		out = self.tool("keep-awake.py")[1]
		self.assertIn("keep-awake: running (pid ", out)
		return int(out.split("pid ")[1].split(")")[0])

	def test_start_replace_stop(self):
		"""One run at a time; stop ends the process that the tool started."""
		self.assertIn("not running", self.tool("keep-awake.py", "status")[1])
		rc, out = self.tool("keep-awake.py", "0.5")
		self.assertEqual(rc, 0, out)
		first = self.pid()
		await_text(self.args, "1800")	# the stand-in is a process of its own: it may write after the command has returned
		self.assertIn("1800", self.args.read_text())
		self.assertEqual(self.tool("keep-awake.py", "1")[0], 0)
		second = self.pid()
		self.assertNotEqual(first, second)
		self.assertIn("stopped", self.tool("keep-awake.py", "stop")[1])
		self.assertIn("was not running", self.tool("keep-awake.py", "stop")[1])
		tool = self.module("keep-awake.py")
		with mock.patch.object(tool.sys, "path", list(sys.path)):
			processes = tool.kit()[0]
		for pid in (first, second):
			for _ in range(500):
				if not processes.pid_alive(pid) or processes.pid_zombie(pid):
					break
				threading.Event().wait(0.02)
			else:
				self.fail("process %d still runs" % pid)

	def test_foreign_process_is_left_alone_and_bad_hours_refused(self):
		"""A record whose start time does not fit is not ended; hours must be a usable number."""
		record = Path(self.p.state) / "keep-awake.json"
		record.parent.mkdir(parents=True, exist_ok=True)
		record.write_text(json.dumps({"pid": os.getpid(), "start": "1", "until": 0}), encoding="utf-8")
		self.assertIn("was not running", self.tool("keep-awake.py", "stop")[1])
		for hours in ("0", "-1", "nan", "1000", "soon"):
			self.assertEqual(self.tool("keep-awake.py", hours)[0], 2, hours)

	def test_without_a_program(self):
		"""No program of this system: a SKIP line, exit 0, no record."""
		tool = self.module("keep-awake.py")
		out = io.StringIO()
		with mock.patch.object(tool.shutil, "which", return_value=None), contextlib.redirect_stdout(out):
			self.assertEqual(tool.start(None, os.path.join(self.p.tmp, "record"), 60), 0)
		self.assertIn("SKIP:", out.getvalue())
		self.assertFalse(os.path.exists(os.path.join(self.p.tmp, "record")))


class Answers(http.server.BaseHTTPRequestHandler):
	"""A stand-in for the API (and, on a second port, for the host that serves the logs)."""

	def log_message(self, *args):
		"""Say nothing."""

	def do_GET(self):
		"""Answer from the table of the server; record the token header."""
		self.server.seen.append((self.path, self.headers.get("Authorization")))
		status, body = self.server.answers.get(self.path, (404, ""))
		self.send_response(status)
		if status == 302:
			self.send_header("Location", body)
			body = ""
		self.end_headers()
		self.wfile.write(body.encode())


class CiLogs(InProject):
	"""ci-logs.py against a local server."""

	def serve(self):
		"""A server on a free port."""
		server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
		server.answers, server.seen = {}, []
		threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
		self.addCleanup(server.server_close)
		self.addCleanup(server.shutdown)
		return server, "http://127.0.0.1:%d" % server.server_address[1]

	def setUp(self):
		"""One failed run whose log lies on another host."""
		super().setUp()
		self.api, self.url = self.serve()
		self.logs, logs_url = self.serve()
		self.configure({"ci_repo": "own/repo"})
		base, self.sha = "/repos/own/repo/actions", "a" * 40
		job = {"id": 7, "run_id": 5, "name": "tests", "conclusion": "failure", "steps": [{"name": "Run", "conclusion": "failure"}]}
		run = {"id": 5, "run_number": 1, "status": "completed", "conclusion": "failure", "created_at": "2030-01-01", "head_sha": self.sha,
		       "display_title": "change"}
		self.api.answers = {base + "/runs/5/jobs?per_page=50": (200, json.dumps({"jobs": [job]})),
		                    base + "/jobs/7/logs": (302, logs_url + "/blob"),
		                    base + "/runs?head_sha=%s&per_page=50" % self.sha: (200, json.dumps({"workflow_runs": [run]})),
		                    base + "/runs?branch=main&per_page=30": (200, json.dumps({"workflow_runs": [run]}))}
		self.logs.answers = {"/blob": (200, "2030-01-01T00:00:00Z FAIL: test_it (case.Case.test_it)\n")}
		self.p.env["GH_TOKEN"] = "test-token-value"

	def test_run_history_wait(self):
		"""The failing test is named, the token does not follow the redirect and a failed run ends wait with 1."""
		rc, out = self.tool("ci-logs.py", "run", "5", "--api", self.url)
		self.assertEqual(rc, 0, out)
		self.assertIn("TEST FAIL case.Case.test_it.test_it", out)
		self.assertNotIn("test-token-value", out)
		self.assertEqual(self.logs.seen, [("/blob", None)])
		self.assertEqual({auth for _path, auth in self.api.seen}, {"Bearer test-token-value"})
		rc, out = self.tool("ci-logs.py", "history", "--api", self.url)
		self.assertEqual(rc, 0, out)
		self.assertIn("job tests | step Run", out)
		rc, out = self.tool("ci-logs.py", "wait", self.sha, "--api", self.url)
		self.assertEqual(rc, 1, out)
		self.assertIn("RESULT 1:completed:failure", out)

	def test_messages(self):
		"""No repository, an address without https, a short commit id and an unknown run give a clear message."""
		for args, text in ((("run", "5", "--api", "http://example.invalid"), "https"), (("wait", "abc", "--api", self.url), "full commit id"),
		                   (("run", "6", "--api", self.url), "GitHub answered 404")):
			rc, out = self.tool("ci-logs.py", *args)
			self.assertEqual(rc, 2, out)
			self.assertIn(text, out)
			self.assertNotIn("Traceback", out)
		self.configure({})
		self.assertIn("name the repository", self.tool("ci-logs.py", "history")[1])


class Installed(unittest.TestCase):
	"""The tools as part of an install."""

	def test_installed_recorded_and_changed_one_replaced(self):
		"""An install brings the tools and records them; a changed tool is saved, replaced and named."""
		p = tkit.temp_project()
		proj = Path(p.proj)

		def install():
			rc, out, err = p.run("master", "install", p.proj, "--no-self-test")
			self.assertEqual(rc, 0, out + err)
			return out + err

		install()
		folder = proj / "session-master-kit/tools"
		for name in TOOLS + ("README.md", "plugins/cmd_log.py"):
			self.assertTrue((folder / name).is_file(), name)
		original = (folder / "dedupe.py").read_bytes()
		(folder / "dedupe.py").write_bytes(original + b"# own line\n")
		rc, out, err = p.run(str(proj / "session-master-kit/master.py"), "kit-check")
		self.assertIn("tools/dedupe.py", out + err)
		out = install()
		self.assertIn("your changed tools/dedupe.py is saved as ", out)
		self.assertEqual((folder / "dedupe.py").read_bytes(), original)


if __name__ == "__main__":
	unittest.main()
