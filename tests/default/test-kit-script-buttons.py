"""Script buttons of questions: what is refused, what is stored and what the dashboard shows. No script is left running; the runs
themselves are checked by tests/integration/check_script_runs.py."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest import mock
import shutil
for _name in [k for k in os.environ if k.startswith(("SMK_AGENT", "SESSION_MASTER_", "CLAUDE_", "MASTER_"))]:
	del os.environ[_name]  # the cases act as a master, also when an agent runs them
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402, F401  (shared test helper)
import dashfix as F  # noqa: E402
from dash_request import Client  # noqa: E402


class Buttons(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		F.build()
		os.environ.update(F.ENV)
		cls.client = Client(F.KIT)
		cls.ledger = cls.client.api.D.M._submod("ledger")
		from smk.session import script_runs
		from smk.ledger import script_actions
		cls.runs, cls.actions = script_runs, script_actions
		cls.folder = Path(F.PROJ) / "scripts"
		cls.folder.mkdir(exist_ok=True)
		cls.outside = Path(F.TMP) / "outside.sh"
		cls.outside.write_text("#!/bin/sh\necho out\n", encoding="utf-8")
		cls.server_id = json.loads(cls.client.request("GET", "/api/server-id")[2])["server_id"]

	def script(self, name, text="#!/bin/sh\necho hello\n"):
		path = self.folder / name
		path.write_text(text, encoding="utf-8", newline="\n")
		return "scripts/" + name

	def question(self, *action, title="Buttons"):
		code, out = F.cli("q-add", "--title", title, "Text of the question?", *action)
		self.assertEqual(code, 0, out)
		return int(out.split("added Q")[1].split(":")[0])

	def of(self, n):
		return self.actions.of(self.ledger.ledger_events(False), n)

	def post(self, path, body, status, origin="http://127.0.0.1:8000"):
		code, _, raw = self.client.request("POST", "/api/v2/questions" + path, {"Content-Type": "application/json", "Origin": origin},
		                                   json.dumps(body).encode())
		self.assertEqual(code, status, raw[:500])
		return json.loads(raw)

	def detail(self, n):
		code, _, raw = self.client.request("GET", "/api/v2/questions/%d" % n)
		self.assertEqual(code, 200, raw[:500])
		return json.loads(raw)["data"]

	def test_stored_and_shown(self):
		script = self.script("a.sh")
		inbox = self.ledger.M.read_inbox()[0]
		n = self.question("--action", "<b>One</b>", script, "x", "--long", "--action", "Two", script)
		first, second = self.of(n)
		self.assertEqual((first["label"], first["args"], second["args"]), ("<b>One</b>", ["x", "--long"], []))
		self.assertEqual(first["path"], os.path.realpath(self.folder / "a.sh"))
		self.assertEqual(len(first["sha256"]), 64)
		q = self.detail(n)
		self.assertTrue(q["scripts_active"])
		self.assertEqual([(s["label"], s["script"], s["status"]) for s in q["scripts"]], [("<b>One</b>", "a.sh", "ready"), ("Two", "a.sh", "ready")])
		self.assertNotIn("path", q["scripts"][0])
		self.assertEqual(self.ledger.M.read_inbox()[0], inbox)
		revision = q["revision"]
		F.cli("q-action", n, "--action", "Three", script, check=True)
		q = self.detail(n)
		self.assertEqual(([s["label"] for s in q["scripts"]], q["revision"]), (["Three"], revision))
		F.cli("q-action", n, "--clear", check=True)
		self.assertEqual(self.detail(n)["scripts"], [])

	def test_refused_attach(self):
		good = self.script("ok.sh")
		n = self.question()
		(self.folder / "link.sh").symlink_to(self.outside)
		self.script("plain.txt", "echo no\n")
		self.script("big.sh", "#" * (self.runs.MAX_SCRIPT + 1))
		for bad in (str(self.outside), "scripts/link.sh", "scripts", "scripts/missing.sh", "scripts/plain.txt", "scripts/big.sh"):
			code, out = F.cli("q-action", n, "--action", "L", bad)
			self.assertNotEqual(code, 0, bad)
		for spec in (["", good], ["x" * 81, good], ["no script"]):
			self.assertNotEqual(F.cli("q-action", n, "--action", *spec)[0], 0, spec)
		self.assertEqual(self.of(n), [])
		code, out = F.cli("q-add", "--title", "Refused whole", "text", "--action", "L", str(self.outside))
		self.assertNotEqual(code, 0)
		self.assertNotIn("added Q", out)
		before = self.detail(n)["revision"]
		self.assertNotEqual(F.cli("q-write", n, "new text", "--action", "L", str(self.outside))[0], 0)
		self.assertEqual(self.detail(n)["revision"], before)

	def test_only_with_a_live_claim_of_this_session(self):
		script = self.script("claim.sh")
		n = self.question()
		F.cli("q-action", n, "--action", "Kept", script, check=True)
		lock = Path(F.STATE) / "master.json"
		saved = lock.read_text(encoding="utf-8")
		foreign = dict(json.loads(saved), pid=1, lstart="", session_id="someone-else", fence_token=999)
		dead = dict(json.loads(saved), lstart="Thu Jan  1 00:00:00 1970")
		try:
			for text in (None, json.dumps(dead), json.dumps(foreign)):
				lock.unlink(missing_ok=True) if text is None else lock.write_text(text, encoding="utf-8")
				for args in (["--action", "L", script], ["--clear"]):
					code, out = F.cli("q-action", n, *args)
					self.assertNotEqual(code, 0, (text, args, out))
					self.assertIn("BLOCKED", out)
				self.assertNotEqual(F.cli("q-write", n, "other", "--action", "L", script)[0], 0, text)
		finally:
			lock.write_text(saved, encoding="utf-8")
		self.assertEqual([a["label"] for a in self.of(n)], ["Kept"])

	def test_quoting_does_not_pass_the_hook(self):
		for command in ('master.py q-write 1 x "--action" L s.sh', "master.py q-write 1 x '--action' L s.sh",
		                './master.py q-write 1 x --act""ion L s.sh', 'mas\'\'ter.py q-write 1 x --act\\ion L s.sh',
		                "master.py q-write 1 x --act\\\nion L s.sh", 'master.py q-"action" 1 --clear'):
			payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s", "agent_id": "sub"}
			done = subprocess.run([sys.executable, "-I", F.MASTER, "hook"], cwd=F.PROJ, env=F.ENV, input=json.dumps(payload), capture_output=True, text=True)
			self.assertIn("only the master attaches", done.stdout + done.stderr, command)

	def test_first_line_options(self):
		read = self.runs._interpreter
		for first, kind, options in (("/bin/bash -e", "bash", ["-e"]), ("/bin/sh -eu", "sh", ["-eu"]),
		                             ("/usr/bin/env -S bash -eo pipefail", "bash", ["-eo", "pipefail"]),
		                             ("/usr/bin/env python3", "python", []), ("/usr/bin/python3 -u -Wignore", "python", ["-u", "-Wignore"])):
			with mock.patch.object(os.path, "isfile", return_value=True):  # which programs exist is not this test's matter
				self.assertEqual(read("x", b"#!" + first.encode() + b"\n")[:2], (kind, options), first)
		n = self.question()
		for first in ("/bin/bash -c", "/bin/sh -s", "/bin/bash --norc", "/usr/bin/env -i bash", "/usr/bin/python3 -x",
		              "/usr/bin/python3 -W ignore", "/bin/bash -o", "/bin/bash -e extra"):
			self.script("first.sh", "#!%s\necho no\n" % first)
			code, out = F.cli("q-action", n, "--action", "L", "scripts/first.sh")
			self.assertNotEqual(code, 0, first)
			self.assertIn("cannot pass on exactly", out, first)

	def test_first_line_names_the_interpreter_that_runs(self):
		read = self.runs._interpreter
		named = lambda first: read("x", b"#!" + first.encode() + b"\n")[2]
		self.assertEqual(named("/usr/bin/env bash"), "")
		if os.name != "nt":
			with mock.patch.object(shutil, "which", return_value="/opt/own/bash"), mock.patch.object(os.path, "isfile", return_value=True):
				self.assertEqual((named("/bin/bash"), named("/bin/sh -e")), ("/bin/bash", "/bin/sh"))
				self.assertEqual(named("/opt/own/bash"), "/opt/own/bash")
			with mock.patch.object(os.path, "isfile", return_value=False):
				for first in ("/bin/bash", "/bin/sh", "/usr/bin/python3"):
					with self.assertRaisesRegex(Exception, "names another interpreter", msg=first):
						named(first)
			if " " not in sys.executable:
				self.assertEqual(named(sys.executable), sys.executable)
		n = self.question()
		for first in ("/nonexistent/venv/bin/python", "/usr/bin/env python2", "/usr/bin/env python", "/nonexistent/bin/bash",
		              "/nonexistent/env bash", "/usr/local/nothing/sh", "bash"):
			self.script("other.sh", "#!%s\necho no\n" % first)
			code, out = F.cli("q-action", n, "--action", "L", "scripts/other.sh")
			self.assertNotEqual(code, 0, first)
			self.assertIn("names another interpreter", out, first)
		self.assertEqual(self.of(n), [])

	def test_claim_needs_a_name_and_this_session(self):
		from smk.ledger import host, places
		values = {"read_lock": {"name": "boss"}, "session_pid": 7, "owner_state": "alive", "_owner_mismatch": False}
		with mock.patch.object(host, "up", lambda name: lambda *a: values[name]), mock.patch.object(places, "ledger_mode", return_value=True):
			self.actions.refuse_others()
			for key, value in (("read_lock", {"pid": 7}), ("_owner_mismatch", True), ("owner_state", "dead"), ("session_pid", None)):
				with mock.patch.dict(values, {key: value}), self.assertRaisesRegex(Exception, "BLOCKED", msg=key):
					self.actions.refuse_others()

	def test_the_command_word_in_a_text_is_not_refused(self):
		def hook(command):
			payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s", "agent_id": "sub"}
			done = subprocess.run([sys.executable, "-I", F.MASTER, "hook"], cwd=F.PROJ, env=F.ENV, input=json.dumps(payload), capture_output=True, text=True)
			return "only the master attaches" in done.stdout + done.stderr
		for command in ("python3 session-master-kit/master.py post --from job 'the q-action command is documented'",
		                "python3 session-master-kit/master.py q-list; grep -n q-action notes.txt"):
			self.assertFalse(hook(command), command)
		for command in ("python3 session-master-kit/master.py --project home q-action 1 --clear",
		                "M=session-master-kit/master.py; python3 $M q-action 1 --clear",
		                "python3 -c 'run([\"master.py\", \"q-action\", \"1\"])'"):
			self.assertTrue(hook(command), command)

	def test_a_long_command_does_not_stall_the_check(self):
		from smk.hooks.before_tool import _changes_buttons
		for head, part in (("master.py ", ",-a"), ("master.py ", " -a b"), ("master.py", " -a,-b,c"), ("", "master.py "), ("master.py ", "$a")):
			command = head + part * (100_000 // len(part))
			start = time.process_time()	# the work of the check itself: a busy machine does not count
			self.assertFalse(_changes_buttons(command), part)
			self.assertTrue(_changes_buttons(command + " master.py q-action"), part)
			self.assertLess(time.process_time() - start, 1, part)

	def test_limits(self):
		script = self.script("lim.sh")
		n = self.question()
		refused = [["--action", "a\x1bb", script], ["--action", "a\nb", script], ["--action", "L", script, *["a"] * 33],
		           ["--action", "L", script, "a" * 1001], [w for i in range(7) for w in ("--action", "L%d" % i, script)]]
		for args in refused:
			self.assertNotEqual(F.cli("q-action", n, *args)[0], 0, args[:4])
		self.assertEqual(self.of(n), [])
		F.cli("q-action", n, "--action", "L" * 80, script, *["a" * 1000] * 32, check=True)

	@unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFO on this system")
	def test_a_fifo_is_not_a_script(self):
		os.mkfifo(self.folder / "pipe.sh")
		n = self.question()
		code, out = F.cli("q-action", n, "--action", "L", "scripts/pipe.sh")
		self.assertNotEqual(code, 0, out)
		self.assertIn("not a plain file", out)

	def test_a_cut_python_script_does_not_run(self):
		cut = self.folder / "cut.ran"
		code = "open(%r, 'w')\n" % str(cut)
		done = subprocess.run([sys.executable, "-I", "-c", self.runs._PYTHON, "x.py"], input=b"%d\n" % (len(code) + 50) + code.encode(),
		                      capture_output=True)
		self.assertEqual(done.returncode, 125, done.stderr)
		self.assertFalse(cut.exists())

	def test_stored_limits_are_checked_at_the_start(self):
		self.script("st.sh")
		n = self.question("--action", "Good", "scripts/st.sh")
		good = self.of(n)[0]
		for change in ({"label": "x" * 81}, {"label": "a\nb"}, {"args": ["a"] * 33}, {"args": ["a" * 1001]}, {"args": "-c"}):
			with self.assertRaisesRegex(Exception, "At most|label needs"):
				self.runs.check(dict(good, **change), "home")
		from smk.ledger import append
		many = [dict(good, id="%012d" % i) for i in range(7)]
		append.ledger_append([{"kind": "q", "id": n, "event": "script", "actions": many}])
		with self.assertRaisesRegex(Exception, "At most 6"):
			self.runs.start(self.ledger.ledger_events(False), n, many[0]["id"])
		self.assertFalse((Path(F.STATE) / "question-scripts" / "runs.json").exists())

	def test_options_of_the_command_are_not_swallowed(self):
		script = self.script("opt.sh")
		for tail in (["--default", "a"], ["--task", "1"]):
			code, out = F.cli("q-add", "--title", "Swallow", "Pick?", "--action", "L", script, *tail)
			self.assertNotEqual(code, 0, tail)
			self.assertIn("--end-action", out)
			self.assertNotIn("added Q", out)
		n = self.question()
		self.assertNotEqual(F.cli("q-write", n, "text", "--action", "L", script, "--ask")[0], 0)
		self.assertNotEqual(F.cli("q-action", n, "--action", "L", script, "--clear", "--action", "M", script)[0], 0)
		n = self.question("--action", "L", script, "--default", "--end-action", "--default", "a")
		self.assertEqual(self.of(n)[0]["args"], ["--default"])

	def test_end_of_a_run_is_urgent(self):
		from smk.session import batching
		self.assertTrue(batching.urgent({"from": "script-button", "text": "Q1 script ended"}))

	def test_state_folder_is_allowed(self):
		path = Path(F.STATE) / "in-state.py"
		path.write_text("print(1)\n", encoding="utf-8")
		n = self.question("--action", "State", str(path))
		self.assertEqual(self.of(n)[0]["path"], os.path.realpath(path))

	def test_only_the_master(self):
		script = self.script("m.sh")
		n = self.question()
		args = ["q-action", str(n), "--action", "L", script]
		for extra in ({"SMK_AGENT_JOB": "worker"}, {"SESSION_MASTER_DASHBOARD_WRITE": "1"}, {"SESSION_MASTER_FENCE_TOKEN": "999"}):
			done = subprocess.run([sys.executable, "-I", F.MASTER, *args], cwd=F.PROJ, env=dict(F.ENV, **extra), capture_output=True, text=True)
			self.assertNotEqual(done.returncode, 0, extra)
			self.assertIn("BLOCKED", done.stdout + done.stderr, extra)
		for command in ("python3 -I session-master-kit/master.py q-action 1 --clear", "master.py q-add --title t x --action L s.sh"):
			payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, "session_id": "s", "agent_id": "sub"}
			done = subprocess.run([sys.executable, "-I", F.MASTER, "hook"], cwd=F.PROJ, env=F.ENV, input=json.dumps(payload), capture_output=True, text=True)
			self.assertIn("only the master attaches", done.stdout + done.stderr, command)
		self.assertEqual(self.of(n), [])

	def test_changed_or_moved_script_is_refused(self):
		self.script("c.sh")
		n = self.question("--action", "Changed", "scripts/c.sh")
		action = self.of(n)[0]
		self.assertEqual(self.runs.check(action, "home"), b"#!/bin/sh\necho hello\n")
		self.script("c.sh", "#!/bin/sh\necho other\n")
		with self.assertRaisesRegex(Exception, "changed since"):
			self.runs.check(action, "home")
		error = self.post("/%d/scripts/%s/start" % (n, action["id"]), {"server_id": self.server_id}, 409)["error"]
		self.assertIn("changed since", error["message"])
		# the same bytes, reached through a link that now leads outside
		(self.folder / "c.sh").unlink()
		self.outside.write_text("#!/bin/sh\necho hello\n", encoding="utf-8", newline="\n")
		(self.folder / "c.sh").symlink_to(self.outside)
		with self.assertRaisesRegex(Exception, "outside"):
			self.runs.check(action, "home")

	def test_request_contract(self):
		n = self.question("--action", "Go", self.script("r.sh"))
		path = "/%d/scripts/%s/start" % (n, self.of(n)[0]["id"])
		self.post(path, {"server_id": self.server_id}, 403, origin="http://example.org")
		self.post(path, {"server_id": "0" * 32}, 409)
		for extra in ({"command": "id"}, {"path": "/bin/sh"}, {"args": ["-c"]}):
			self.post(path, dict(extra, server_id=self.server_id), 400)
		self.post("/%d/scripts/%s/start" % (n, "0" * 12), {"server_id": self.server_id}, 409)
		self.post("/%d/scripts/%s/stop" % (n, self.of(n)[0]["id"]), {"server_id": self.server_id}, 409)
		self.assertFalse((Path(F.STATE) / "question-scripts" / "runs.json").exists())

	def test_answered_question_is_inactive(self):
		n = self.question("--action", "Go", self.script("d.sh"))
		F.cli("q-answer", n, "done", check=True)
		self.assertTrue(self.detail(n)["scripts_active"])	# answered, it waits for the master: still open
		F.cli("q-reply", n, "Ran it", check=True)
		F.cli("q-done", n, "finished", check=True)
		q = self.detail(n)
		self.assertFalse(q["scripts_active"])
		self.assertEqual(len(q["scripts"]), 1)
		error = self.post("/%d/scripts/%s/start" % (n, q["scripts"][0]["id"]), {"server_id": self.server_id}, 409)["error"]
		self.assertIn("not active", error["message"])

	def test_chat_line_leaves_the_turn(self):
		n = self.question("--action", "Go", self.script("e.sh"))
		before = self.detail(n)
		self.actions.chat_line(n, "run1", "Script 'Go': done, exit 0. Log: x")
		self.actions.chat_line(n, "run1", "Script 'Go': done, exit 0. Log: x")
		q = self.detail(n)
		self.assertEqual([m["side"] for m in q["messages"]], ["master", "script"])
		for field in ("revision", "turn", "options", "exchange_count", "read"):
			self.assertEqual(q[field], before[field], field)

	def test_page_shows_text_only(self):
		page = (Path(F.KIT) / "assets" / "v2" / "index.html").read_text(encoding="utf-8")
		self.assertIn("x-text=\"'▶ Run: ' + s.label\"", page)
		self.assertIn("Runs a script", page)
		self.assertNotIn("x-html=\"s.", page)
		code = (Path(F.KIT) / "assets" / "v2" / "app.js").read_text(encoding="utf-8")
		note = "Stops the script. A program it opened in its own session, such as a game window, stays open."
		self.assertIn("scriptStopNote: '%s'" % note, code)
		self.assertIn("if (s.status === 'failed' && s.note === 'stopped') return 'Stopped ' + fmtWhen(s.ended) + '. ' + this.scriptStopNote;", code)
		self.assertIn(':title="scriptStopNote"', page)


if __name__ == "__main__":
	unittest.main()
