#!/usr/bin/env python3
"""Tests of log-search.py (the search of session logs). Planted data only, in a temporary folder with its own HOME."""
import atexit, glob, json, os, shutil, sqlite3, stat, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

BASE = os.path.realpath(tempfile.mkdtemp(prefix="kit-log-search-"))
atexit.register(shutil.rmtree, BASE, True)
PROJECT = BASE + "/alpha"
KIT = tkit.copy_kit(PROJECT + "/session-master-kit")
TOOL = KIT + "/log-search.py"

def user(text, ts, cwd, entry="claude-vscode", **kw):
	o = {"type": "user", "message": {"role": "user", "content": text}, "timestamp": ts, "cwd": cwd, "entrypoint": entry, "isSidechain": False}
	if entry == "claude-vscode":
		o["origin"] = {"kind": "human"}
	o.update(kw)
	return o


def reply(text, ts, cwd, entry="claude-vscode"):
	return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}, "timestamp": ts, "cwd": cwd,
	        "entrypoint": entry}


def bash(tid, cmd, ts, cwd, entry="sdk-cli"):
	return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tid, "name": "Bash",
	        "input": {"command": cmd}}]}, "timestamp": ts, "cwd": cwd, "entrypoint": entry}


def result(tid, text, ts, cwd, err=True):
	return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": text,
	        "is_error": err}]}, "timestamp": ts, "cwd": cwd, "entrypoint": "sdk-cli"}


def at(i):
	return f"2026-12-20T{10 + i // 60:02d}:{i % 60:02d}:00Z"


class Base(unittest.TestCase):
	def setUp(self):
		for name in (".smk", "docs"):
			shutil.rmtree(os.path.join(PROJECT, name), ignore_errors=True)
		t = tempfile.TemporaryDirectory(dir=BASE)
		self.addCleanup(t.cleanup)
		self.d = os.path.realpath(t.name)
		self.home, self.state, self.db = self.d + "/home", self.d + "/state", PROJECT + "/.smk/db/logs.sqlite"
		self.cwd = PROJECT
		self.beta, self.vault = self.d + "/beta", self.d + "/vault"
		os.makedirs(PROJECT + "/docs")
		self.settings()

	def settings(self, projects=None, **log_search):
		log_search.setdefault("max_load", 36)
		config = {"state_dir": self.state, "log_search": log_search,
		          "projects": projects or {"beta": {"folder": self.beta}, "vault": {"folder": self.vault}}}
		with open(KIT + "/session-master-config.json", "w") as f:
			json.dump(config, f)

	def session(self, name, rows, proj="-alpha", mode="w", raw=""):
		p = f"{self.home}/.claude/projects/{proj}/{name}.jsonl"
		os.makedirs(os.path.dirname(p), exist_ok=True)
		with open(p, mode) as f:
			f.write("".join(json.dumps(r) + "\n" for r in rows) + raw)
		return p

	def env(self, **more):
		env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "GEMINI", "ANTIGRAVITY", "SESSION_MASTER",
		                                                               "MASTER_", "SMK_", "LOG_SEARCH"))}
		env.update(HOME=self.home, USERPROFILE=self.home, LOG_SEARCH_NO_KICK="1", LOG_SEARCH_LOAD_NOW="0", SESSION_MASTER_SERVER="off")
		env.update(more)
		return env

	def run_tool(self, *a, ok=True, **env):
		r = subprocess.run([sys.executable, "-I", TOOL, *a], env=self.env(**env), capture_output=True, text=True, timeout=300)
		if ok:
			self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
		return r

	def said(self, text, *more, **env):
		r = self.run_tool("said", text, "--no-index", *more, ok=False, **env)
		if "Traceback" in r.stderr:
			self.fail(r.stderr)
		return r.stdout

	def rows(self, sql="select who, text from entry order by id"):
		c = sqlite3.connect(self.db)
		try:
			return c.execute(sql).fetchall()
		finally:
			c.close()

	def texts(self):
		return sorted(r[1] for r in self.rows())

	def stored(self):
		"""Every byte the tool left on disk (its database, side files, state)."""
		data = b""
		for f in glob.glob(PROJECT + "/.smk/**/*", recursive=True) + glob.glob(self.state + "/**/*", recursive=True):
			if os.path.isfile(f):
				with open(f, "rb") as h:
					data += h.read()
		return data

	def say(self, *texts):
		self.session("s", [user(t, at(i), self.cwd) for i, t in enumerate(texts)])
		self.run_tool("index")


class Exclusions(Base):
	def test_excluded_projects_and_topics_never_enter_the_database(self):
		os.makedirs(PROJECT + "/docs", exist_ok=True)
		with open(PROJECT + "/docs/ledger.jsonl", "w") as f:
			for q, project, text in (("Q1", "vault", "hidden-answer"), ("Q2", "beta", "open answer")):
				f.write(json.dumps({"op": "answer", "ts": at(0), "project": project, "put": {
					q: {"title": "one", "project_id": project}, q + "/1": {"text": text, "project_id": project}}}) + "\n")
		self.session("a", [user("hidden-cwd", at(0), self.vault)], proj="-the-vaultproj")
		self.session("c", [user("hidden-path see " + self.vault + "/x.txt", at(1), self.cwd),
		                   user("hidden-topic zebradeal", at(2), self.cwd), user("plain line", at(3), self.cwd)])
		self.session("d", [reply("hidden-job", at(4), "/agents/t9-zebradeal", "sdk-cli")])
		os.makedirs(self.home + "/.codex/sessions")
		with open(self.home + "/.codex/sessions/hidden-codex.jsonl", "w") as f:
			f.write(json.dumps({"type": "session_meta", "payload": {"cwd": self.vault}}) + "\n")
			f.write(json.dumps({"type": "event_msg", "timestamp": at(0), "payload": {"type": "item_completed", "item": {
				"type": "UserMessage", "content": [{"type": "text", "text": "hidden-codex line"}]}}}) + "\n")
		copilot_home = self.home + "/custom-copilot"
		for name, cwd, prompt in (("public", self.cwd, "copilot question"), ("hidden", self.vault, "hidden-copilot line")):
			dirpath = f"{copilot_home}/session-state/{name}"
			os.makedirs(dirpath)
			with open(dirpath + "/events.jsonl", "w") as f:
				for kind, data in (("session.start", {"context": {"cwd": cwd}}),
				                   ("user.message", {"content": prompt, "transformedContent": "hidden-hook"}),
				                   ("user.message", {"content": "hidden-correction", "delivery": "queued"}),
				                   ("tool.execution_start", {"toolName": "powershell", "toolCallId": "p", "arguments": {"command": "check"}}),
				                   ("tool.execution_complete", {"toolCallId": "p", "shellExecution": {"exitCode": 2}}),
				                   ("assistant.message", {"phase": "final_answer", "content": "copilot answer"})):
					f.write(json.dumps({"type": kind, "timestamp": at(0), "data": data}) + "\n")
		self.settings(exclude_projects=["vault"], exclude_topics=["zebradeal"])
		self.run_tool("index", COPILOT_HOME=copilot_home)
		self.assertEqual(self.texts(), ["$ check\nExit code 2", "Q2 answer: open answer", "copilot answer", "copilot question", "plain line"])
		data = self.stored()
		for word in (b"hidden-", b"zebradeal", b"vaultproj", self.vault.encode() + b"/"):
			self.assertNotIn(word, data, word)

	def test_a_new_exclusion_removes_what_is_stored(self):
		self.session("b", [user("zebradeal in the store", at(0), self.cwd)])
		self.session("c", [user("plain line", at(1), self.cwd), user("beta line", at(2), self.beta)])
		self.run_tool("index")
		self.assertEqual(len(self.rows()), 3)
		self.settings(exclude_topics=["zebradeal"], exclude_projects=["beta"])
		self.said("plain")  # a query applies it, without an index run
		self.assertEqual(self.texts(), ["plain line"])
		self.assertNotIn(b"zebradeal", self.stored())

	def test_a_topic_of_one_project(self):
		self.settings(projects={"beta": {"folder": self.beta, "log_search": {"exclude_topics": [r"\bjournal\b"]}}})
		self.session("s", [user("journal one", at(0), self.beta), user("journal two", at(1), self.cwd)])
		self.run_tool("index")
		self.assertEqual(self.texts(), ["journal two"])

	def test_other_folders_of_the_machine_only_on_request(self):
		self.session("s", [user("from elsewhere", at(0), "/somewhere/else"), user("from here", at(1), self.cwd)])
		self.run_tool("index")
		self.assertEqual(self.texts(), ["from here"])
		self.settings(all_folders=True)
		self.run_tool("index")
		self.assertEqual(self.texts(), ["from elsewhere", "from here"])

	def test_unsafe_settings_are_refused(self):
		for bad, word in (({"embedding": {"enabled": True, "host": "http://models.example:11434"}}, "this machine"),
		                  ({"exclude_topics": ["("]}, "broken pattern"), ({"exclude_projects": "vault"}, "list of texts")):
			self.settings(**bad)
			r = self.run_tool("index", ok=False)
			self.assertNotEqual(r.returncode, 0)
			self.assertIn(word, r.stderr)
			self.assertFalse(os.path.exists(self.db))

	@unittest.skipIf(os.name == "nt", "file modes")
	def test_readable_by_the_user_only(self):
		self.say("hello there")
		for f in [os.path.dirname(self.db)] + glob.glob(self.db + "*"):
			self.assertEqual(stat.S_IMODE(os.stat(f).st_mode) & 0o077, 0, f)


class Index(Base):
	def test_who_and_what_is_left_out(self):
		c = self.cwd
		self.session("m", [
			user("typed by author", at(0), c), reply("master answers", at(1), c),
			{"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "queued by author"},
			 "timestamp": at(2), "cwd": c, "entrypoint": "claude-vscode"},
			user("summary text", at(3), c, isCompactSummary=True), user("meta text", at(4), c, isMeta=True),
			user("<task-notification>done</task-notification>", at(5), c, origin={"kind": "task-notification"}),
			result("z", "tool output words", at(6), c, err=False), user("<ide_opened_file>f</ide_opened_file>\nafter the tag", at(7), c)])
		self.session("ag", [user("You run as agent job t77-x, brief words", at(8), c, entry="sdk-cli"),
		                    reply("interim words", at(9), c, "sdk-cli"), reply("final report words", at(10), c, "sdk-cli")])
		self.run_tool("index")
		self.assertEqual(sorted(self.rows()), sorted([("author", "typed by author"), ("master", "master answers"),
		                 ("author", "queued by author"), ("author", "after the tag"), ("agent", "final report words")]))
		self.assertEqual(self.rows("select job, task from entry where who='agent'"), [("t77-x", "T77")])

	def test_codex_and_reports(self):
		d = self.home + "/.codex/archived_sessions"
		os.makedirs(d)

		def item(t, **kw):
			return {"type": "event_msg", "timestamp": at(0), "payload": {"type": "item_completed", "item": dict(type=t, **kw)}}

		def meta(originator):
			return {"type": "session_meta", "payload": {"cwd": self.cwd, "originator": originator, "thread_source": "user"}}
		for name, rows in (("a", (meta("codex_vscode"), item("UserMessage", content=[{"type": "text", "text": "codex author line"}]),
		                          item("AgentMessage", phase="final_answer", content=[{"type": "Text", "text": "codex master line"}]))),
		                   ("b", (meta("codex_exec"), item("CommandExecution", command=["sh", "-c", "make codexthing"], exit_code=2,
		                                                   aggregated_output="error: no rule")))):
			with open(f"{d}/{name}.jsonl", "w") as f:
				f.write("".join(json.dumps(r) + "\n" for r in rows))
		for folder, text in ((self.state + "/agents/t3-a", "state report words"), (PROJECT + "/.smk/agents/t4-b", "project report words")):
			os.makedirs(folder)
			with open(folder + "/report.md", "w") as f:
				f.write(text)
		self.run_tool("index")
		got = self.rows("select who, text from entry")
		self.assertEqual(sorted(g[0] for g in got), ["agent", "agent", "author", "failed", "master"], got)
		self.assertIn("make codexthing", dict(got)["failed"])

	def test_gemini(self):
		def gem(t, content="", **kw):
			return dict(type=t, content=content, created_at=at(0), status="DONE",
			            source="MODEL" if t in ("GENERIC", "PLANNER_RESPONSE") else "USER_EXPLICIT", **kw)

		def conversation(app, cid, rows, workspace, title=""):
			d = f"{self.home}/.gemini/{app}/brain/{cid}/.system_generated/logs"
			os.makedirs(d)
			with open(d + "/transcript_full.jsonl", "w") as f:
				f.write("".join(json.dumps(r) + "\n" for r in rows))
			c = sqlite3.connect(f"{self.home}/.gemini/{app}/conversation_summaries.db")
			c.execute("create table if not exists conversation_summaries(conversation_id, workspace_uris, title, parent_conversation_id)")
			c.execute("insert into conversation_summaries values(?,?,?,'')", (cid, json.dumps(["file://" + workspace]), title))
			c.commit()
			c.close()

		def ask(text):
			return gem("USER_INPUT", f"<USER_REQUEST>\n{text}\n</USER_REQUEST>")
		conversation("antigravity", "c1", [ask("typed in the app"), gem("PLANNER_RESPONSE", "app reply")], self.cwd)
		conversation("antigravity-cli", "c2", [ask("scripted words"), gem("PLANNER_RESPONSE", "cli final")], self.cwd)
		conversation("antigravity", "c3", [ask("invented title line")], self.cwd, "zebradeal draft")
		self.settings(exclude_topics=["zebradeal"])
		self.run_tool("index")
		self.assertEqual(sorted(self.rows()), [("agent", "cli final"), ("author", "typed in the app"), ("master", "app reply")])

	def test_incremental_no_loss_no_double(self):
		half = json.dumps(user("second line", at(1), self.cwd))
		p = self.session("s", [user("first line", at(0), self.cwd)], raw=half[:40])
		self.run_tool("index")
		self.run_tool("index")
		self.assertEqual(len(self.rows()), 1)
		with open(p, "a") as f:
			f.write(half[40:] + "\n")
		self.session("t-copy", [user("first line", at(0), self.cwd)])  # a forked session repeats records
		self.run_tool("index")
		self.assertEqual(self.texts(), ["first line", "second line"])

	def test_a_shrunk_or_changed_session_is_read_again(self):
		first = [user("kept line " + "x" * 400, at(0), self.cwd), user("old words", at(1), self.cwd)]
		self.session("s", first)
		self.run_tool("index")
		self.session("s", [first[0], user("new words and more of them", at(2), self.cwd)])  # longer, same start
		self.run_tool("index")
		self.assertNotIn("old words", self.texts())
		self.assertIn("new words and more of them", self.texts())
		self.session("s", [first[0]])
		self.run_tool("index")
		self.assertEqual(len(self.rows()), 1)

	def test_interrupted_run(self):
		self.session("s", [user(f"line {i}", at(i), self.cwd) for i in range(20)])
		self.assertNotEqual(self.run_tool("index", ok=False, LOG_SEARCH_CHUNK="300", LOG_SEARCH_DIE_AFTER="3").returncode, 0)
		self.assertTrue(0 < len(self.rows()) < 20)
		self.run_tool("index", LOG_SEARCH_CHUNK="300")
		self.assertEqual([r[0] for r in self.rows("select line from entry order by id")], list(range(1, 21)))

	def test_two_runs_at_once(self):
		for s in range(4):
			self.session(f"s{s}", [user(f"s{s} line {i}", f"2026-12-20T1{s}:{i:02d}:00Z", self.cwd) for i in range(20)])
		ps = [subprocess.Popen([sys.executable, "-I", TOOL, "index"], env=self.env(), stdout=subprocess.DEVNULL) for _ in range(3)]
		self.assertEqual([p.wait(300) for p in ps], [0] * 3)
		self.run_tool("index")
		self.assertEqual(len(self.rows()), 80)

	def test_stops_above_the_load_limit(self):
		self.session("s", [user("x y z", at(0), self.cwd)])
		self.assertIn("load", self.run_tool("index", LOG_SEARCH_LOAD_NOW="37").stdout)
		self.assertEqual(self.rows(), [])


class Commands(Base):
	def setUp(self):
		super().setUp()
		c = self.cwd
		self.session("m", [reply("I will build it for Linux.", at(0), c), user("same for Mac", at(1), c),
		                   reply("Doing the Mac build for T12 now.", at(2), c), user("the same colour for every macro", at(3), c)])
		self.session("ag", [user("You run as agent job t77-fix, brief", at(4), c, entry="sdk-cli"),
		                    bash("a", "python3 -m unittest test_queue", at(5), c),
		                    result("a", "FAIL: test_start\nAssertionError: queue stuck\nFAILED (failures=1)", at(6), c, err=False),
		                    bash("b", "mvn -q package", at(7), c), result("b", "Exit code 1\n[ERROR] BUILD FAILURE compile", at(8), c),
		                    reply("Queue repaired, tests green.", at(9), c, "sdk-cli")])
		with open(PROJECT + "/docs/ledger.jsonl", "w") as f:
			f.write(json.dumps({"op": "answer", "ts": at(10), "put": {"Q5/1": {"text": "keep both paintings", "project_id": "beta"}}}) + "\n")
		os.makedirs(PROJECT + "/docs/ledger.jsonl.history")
		with open(PROJECT + "/docs/ledger.jsonl.history/0001-0002-x.jsonl", "w") as f:
			f.write(json.dumps({"op": "followup", "ts": at(0), "put": {"Q1/1": {"text": "old lantern answer"}}}) + "\n")
		self.run_tool("index")

	def test_said(self):
		out = self.run_tool("said", "same for Mac").stdout
		self.assertEqual(out.count('author: "'), 1, out)
		for part in ("I will build it for Linux", "Doing the Mac build", "m.jsonl:2"):
			self.assertIn(part, out)
		self.assertIn("keep both paintings", self.said("paintings keep"))  # an answer in the ledger is the author's words
		self.assertIn("old lantern answer", self.said("lantern"))
		for args in (("zzznothing",), ("same", "--since", "2026-12-27"), ("same", "--project", "vault")):
			self.assertEqual(self.run_tool("said", *args, ok=False).returncode, 1, args)
		self.assertEqual(self.said("same", "--limit", "1").count('author: "'), 1)

	def test_failed_job_and_show(self):
		out = self.run_tool("failed", "test_queue").stdout
		self.assertIn("AssertionError: queue stuck", out)
		self.assertIn("t77-fix", out)
		out = self.run_tool("job", "t77-fix").stdout
		self.assertIn("Queue repaired", out)
		self.assertIn("BUILD FAILURE", out)
		os.makedirs(PROJECT + "/docs/agent-status")
		with open(PROJECT + "/docs/agent-status/t77-fix.md", "w") as f:
			f.write(f"STATUS: DONE well\n")
		out = self.run_tool("job", "t77-fix").stdout
		self.assertIn("STATUS: DONE well", out)
		self.assertIn("same for Mac", self.run_tool("show", self.said("same for Mac").split()[0]).stdout)

	def test_several_searches_print_each_message_once(self):
		out = self.run_tool("said", "Mac", "same", "colour", "zebra", "--no-index", "--exact").stdout
		self.assertEqual(out.count('author: "same for Mac"'), 1)
		self.assertIn("[search 1,2]", out)
		self.assertIn("no match: search 4", out)

	def test_query_times_are_recorded_without_the_query(self):
		self.said("Mac")
		with open(self.state + "/sqlite-metrics.jsonl") as f:
			text = f.read()
		rec = json.loads(text.splitlines()[-1])
		self.assertEqual((rec["tool"], rec["op"], rec["ok"]), ("log-search", "said", True))
		self.assertGreater(rec["result_count"], 0)
		self.assertNotIn("Mac", text.replace('"tool":"log-search"', ""))


class Query(Base):
	def test_never_indexes_and_says_the_age(self):
		self.session("s", [user("hidden until indexed", at(0), self.cwd)])
		r = self.run_tool("said", "hidden", ok=False)
		self.assertEqual((r.returncode, self.rows()), (1, []))
		self.assertIn("never completed", r.stderr)
		self.run_tool("index")
		self.assertIn("index 0 min old", self.run_tool("said", "hidden").stderr)

	def test_show_one_hit_whole(self):
		p = self.session("s", [user("lantern " + "word " * 1500 + f"the very end", at(1), self.cwd)])
		self.run_tool("index")
		out = self.run_tool("show", p + ":1").stdout
		self.assertIn("the very end", out)
		os.remove(p)
		self.assertIn("the stored text", self.run_tool("show", p + ":1").stdout)

	def test_a_database_without_the_later_parts(self):
		self.say("the explosive is wet", "a barrel")
		c = sqlite3.connect(self.db)
		for t in ("word", "related", "vec", "kw"):
			c.execute("drop table if exists " + t)
		c.execute("alter table files drop column tail")
		c.execute("delete from meta where k in ('words_id','co_at','kw_stamp','excluded')")
		c.commit()
		c.close()
		self.assertIn("a barrel", self.said("barrel"))
		self.assertIn("barrel: 1 messages", self.run_tool("words", "barrel", "--no-index").stdout)

	def test_an_older_layout_is_set_aside(self):
		os.makedirs(os.path.dirname(self.db))
		c = sqlite3.connect(self.db)
		c.execute("create table entry(id integer primary key, text text)")
		c.commit()
		c.close()
		self.say("after the change")
		self.assertEqual(len(self.rows()), 1)
		self.assertTrue(os.path.isfile(self.db + ".old"))


class Words(Base):
	def groups(self, *groups):
		with open(PROJECT + "/docs/keywords.jsonl", "w") as f:
			for words, project in groups:
				f.write(json.dumps({"key": words[0], "words": words, "project": project, "source": "hand"}) + "\n")

	def test_expansion_only_without_exact_hits(self):
		self.settings(exclude_topics=[r"\bQ5\b", r"\bT12\b", "privatebid"])
		self.groups((["barrel", "explosive", "keg"], "all"))
		with open(PROJECT + "/docs/ledger.jsonl", "w") as f:
			put = {"T12": dict(source="dashboard", text="Storage", added="2026-12-20")}
			for q, other in (("Q5", "Outside"), ("Q6", "Outside"), ("Q7", "`privatebid`")):
				put[q], put[q + "/1"] = dict(title="Storage"), dict(side="master", turn="add", text=f"> (b) Remove\n(a) {other} (b) Use `Indoors`")
				put[q + "/2"] = dict(side="author", turn="answer", text="(b)", answered_at=at(5), answer_tasks=[11])
			put.update({"Q6/3": dict(side="author", turn="followup", text="Any news?", ts=at(6)), "Q6/4": dict(side="author", turn="answer", text="Garden shed", ts=at(7)),
			            "T11": dict(source="dashboard", text="Storage", ts=at(4), after=["Q6"]), "T13": dict(source="dashboard", text="Storage", ts=at(3), q=[6])})
			f.write(json.dumps(dict(v=2, n=1, by="user", project="home", op="answer", ts=at(5), put=put)) + "\n")
		self.session("m", [reply("roll the barrel away", at(6), self.cwd), user("barrel from elsewhere", at(7), self.beta)])
		self.say("put a barrel there", "the explosive is wet", "nothing here")
		out = self.run_tool("decided", "barrel", "indoors", "storage", "keg", "--project", "home").stdout
		self.assertRegex(out, r"\A2026-12-20 10:07:00 Q6 Storage - Garden shed\n2026-12-20 10:06:00 Q6 Storage - Any news\?\n   later answer: 2026-12-20 10:07:00 Q6 Garden shed\n"
		                 r"2026-12-20 10:05:00 Q6 Storage - \(b\) Use `Indoors`\n   later answer: 2026-12-20 10:07:00 Q6 Garden shed\n"
		                 r"2026-12-20 10:04:00 T11 Storage\n   newest linked answer: 2026-12-20 10:05:00 Q6 \(b\) Use `Indoors`\n"
		                 r"2026-12-20 10:03:00 T13 Storage\n   newest linked answer: 2026-12-20 10:07:00 Q6 Garden shed\n2026-12-20 10:00:00 #\d+ put a barrel there\n\Z")
		self.assertEqual(self.run_tool("decided", "--brief", "T12", "--project", "home").stdout, out[:out.index("2026-12-20 10:00:00")].replace("\n   ", " | "))
		self.assertNotIn("explosive", self.said("barrel"))
		out = self.said("keg")
		self.assertIn("added words:", out.splitlines()[0])
		self.assertIn("[found by: explosive]", out)
		self.assertLess(out.index("put a barrel there"), out.index("the explosive is wet"))
		self.assertNotIn("explosive", self.said("keg", "--exact"))
		for query in ('"barrel"', "barrel.py", "docs/barrel", "barrel123"):
			self.assertNotIn("explosive is wet", self.said(query), query)

	def test_words_counts_spellings_groups_and_counted_list(self):
		self.groups((["barrel", "explosive"], "all"))
		texts = [f"the goblin carries a lantern, run {w}" for w in "alpha bravo carol delta echo".split()]
		texts += [f"filler number {i} about {chr(97 + i % 26) * 5}" for i in range(80)]
		self.say("the barrel is red", "two barrels and a barrel", "the barred door", *texts)
		out = self.run_tool("words", "barrel", "--no-index").stdout
		self.assertIn("barrel: 2 messages", out)
		self.assertRegex(out, r"similar:.*barred")
		self.assertIn("groups: explosive", out)
		self.assertIn(("lantern",), self.rows("select r from related where w='goblin' and src='co'"))

	def test_add_and_remove(self):
		self.say("the explosive is wet")
		self.run_tool("words", "--add", "barrel = explosive, keg")
		self.assertIn("explosive is wet", self.said("barrel"))
		self.run_tool("words", "--remove", "barrel")
		self.assertNotIn("explosive is wet", self.said("barrel"))
		self.settings(exclude_topics=["zebradeal"])
		for bad in ("cluster = zebradeal",):
			self.assertNotEqual(self.run_tool("words", "--add", bad, ok=False).returncode, 0, bad)

	def test_example_groups_are_read(self):
		shutil.copy(KIT + "/templates/log-words.example.jsonl", PROJECT + "/docs/keywords.jsonl")
		self.say("we delete it")
		self.assertIn("we delete it", self.said("remove"))

	def test_embedding_list_is_built_once_and_read_without_a_model(self):
		self.say(*[f"rogue thief number {i}" for i in range(5)], *[f"scoundrel case {i}" for i in range(5)],
		         *[f"filler {chr(97 + i % 26) * 5} {i}" for i in range(60)])
		self.settings(embedding={"enabled": True}, word_sources=["emb"])
		code = """
import sys; sys.path.insert(0, sys.argv[1])
import kit_loader; kit_loader.install()
from types import SimpleNamespace
from smk.search import helper_llm, log_index, log_words
sent = []
clock = [1000000]
log_words.time = SimpleNamespace(time=lambda: clock[0])
log_words.quiet = lambda: True
log_words.free_memory = lambda: 90
log_words.EMB_BATCH = 1
def embed(cfg, texts, model, timeout):
	assert 0 < timeout <= 30
	if not sent:
		clock[0] += 30
	sent.extend(texts)
	return [{"rogue": [1.0, 0.1], "scoundrel": [1.0, 0.12], "thief": [-1.0, 0.3]}.get(t, [-0.2, -1.0]) for t in texts]
helper_llm.embed = embed
c = log_index.connect()
log_words.daily_embed(c, clock[0] + 30)
assert len(sent) == 1 and c.execute("select count(*) from vec").fetchone()[0] == 1
log_words.daily_embed(c, clock[0] + 30)
assert sorted(sent) == sorted(log_words.eligible(c))
n = len(sent); log_words.daily_embed(c, clock[0] + 30); print(n == len(sent))
"""
		r = subprocess.run([sys.executable, "-I", "-c", code, KIT], env=self.env(), cwd=PROJECT, capture_output=True, text=True, timeout=300)
		self.assertEqual(r.stdout.strip(), "True", r.stderr)
		count = self.rows("select count(*) from vec")[0][0]
		self.assertIn(f"words with a vector: {count}", self.run_tool("stats").stdout)
		self.assertIn("[found by: scoundrel]", self.said("rogue", "--since", at(5)))
		self.settings(word_sources=["emb"])  # switched off: the saved list is not used
		self.assertNotIn("words with a vector:", self.run_tool("stats").stdout)
		self.assertNotIn("scoundrel", self.said("rogue", "--since", at(5)))


if __name__ == "__main__":
	unittest.main()
