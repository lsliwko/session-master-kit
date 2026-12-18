#!/usr/bin/env python3
"""Regression checks for the tool fixes D1 D2 D3 D11 D12 D13 D17 D18 D20 D21 D22 D27 D28 D29 D30 D31 D39 D40 D41 D42 of the tools audit:
one check per finding, each of which fails on the kit before the fix. Temporary projects and state folders only.
Usage: python3 -I tests/default/test-kit-search-index-plugins-and-session-stats.py [KIT_ROOT]"""
import atexit
import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".."))
KIT = os.path.join(ROOT, "session-master-kit")
PLUGINS = os.path.join(ROOT, "examples", "plugins")
TMP = os.path.realpath(tempfile.mkdtemp(prefix="kitfixes256-"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
ENV_DROP = ("SESSION_MASTER_PROJECT_DIR", "CLAUDE_PROJECT_DIR", "GEMINI_PROJECT_DIR", "CODEX_PROJECT_DIR", "SESSION_MASTER_DIR",
            "CLAUDE_MASTER_DIR", "GEMINI_MASTER_DIR", "CODEX_MASTER_DIR", "CLAUDE_RAG_DIR", "CODE_SEARCH_DB", "SESSION_MASTER_SEARCH_VIA",
            "SESSION_MASTER_STATE_DIR", "SESSION_MASTER_FENCE", "SMK_SEARCH_NO_METRICS", "SMK_HOST_TELEMETRY_CACHE_DIR")
_N = [0]


def load(name, path):
	"""Import the module file PATH as NAME (also registered in sys.modules)."""
	return tkit.load_path(name, path, register=True)


_KIT_COPY = []


def kit_copy():
	"""A copy of the kit folder with the example plugins in its plugins/ folder (the layout of an installed kit); returns its path."""
	if not _KIT_COPY:
		dest = os.path.join(TMP, "installed", "session-master-kit")
		tkit.copy_kit(dest, KIT, skip=("__pycache__", ".DS_Store", ".state", ))
		shutil.copytree(PLUGINS, os.path.join(dest, "plugins"), ignore=shutil.ignore_patterns("__pycache__"))
		_KIT_COPY.append(dest)
	return _KIT_COPY[0]


def fresh(name):
	"""A new empty folder under the temp root."""
	_N[0] += 1
	d = os.path.join(TMP, "%s%d" % (name, _N[0]))
	os.makedirs(d)
	return d


def write(path, text):
	"""Write TEXT to PATH (folders are created)."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "w", encoding="utf-8") as f:
		f.write(text)


def env_for(proj, state, rag):
	"""The environment of a script run in the temp project PROJ."""
	env = {k: v for k, v in os.environ.items() if k not in ENV_DROP}
	env.update(CLAUDE_PROJECT_DIR=proj, SESSION_MASTER_PROJECT_DIR=proj, CLAUDE_MASTER_DIR=state, SESSION_MASTER_DIR=state, CLAUDE_RAG_DIR=rag,
	           MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
	return env


class FakeApi:
	"""The part of the plugin API the example plugins use; everything it is given is kept for the test."""

	def __init__(self, state, project, config=None):
		"""State folder, project folder and the plugin's configuration."""
		self.state, self.project_dir, self.cfg = state, project, config or {}
		self.commands, self.checks, self.events = {}, [], {}

	def config(self, section=None):
		"""The plugin configuration."""
		return dict(self.cfg)

	def state_path(self, name):
		"""<state>/plugins/<plugin>/<name>, folder created."""
		d = os.path.join(self.state, "plugins", "plugin")
		os.makedirs(d, exist_ok=True)
		return os.path.join(d, name)

	def command(self, name, fn, **kw):
		"""Keep the command."""
		self.commands[name] = fn

	def hook_check(self, fn):
		"""Keep the hook check."""
		self.checks.append(fn)

	def on(self, event, fn):
		"""Keep the event callback."""
		self.events[event] = fn

	def on_claim(self, fn):
		"""Ignored."""

	def on_status(self, fn):
		"""Ignored."""

	def on_session_start(self, fn):
		"""Ignored."""

	def on_prompt(self, fn):
		"""Ignored."""

	def on_post_tool(self, fn):
		"""Ignored."""

	def brief_pitfalls(self, fn):
		"""Ignored."""

	def log(self, *a):
		"""Ignored."""


class CodeSearch(unittest.TestCase):
	"""D1, D29, D30 (code-search.py)."""

	def setUp(self):
		"""A project with one class file and a YAML file under .github/."""
		self.proj, self.state, self.rag = fresh("cs-proj"), fresh("cs-state"), fresh("cs-rag")
		write(os.path.join(self.proj, ".claude", "session-master-config.json"),
		      json.dumps({"code_search": {"data_entries": {"xml": {"files": {}, "elements": []}}}}))
		write(os.path.join(self.proj, "m.py"), "class Foo:\n    def bar(self):\n        return 1\n")
		write(os.path.join(self.proj, ".github", "x.yml"), "service:\n  name: widgetizer\n")
		self.env = env_for(self.proj, self.state, self.rag)
		self.assertEqual(self.cs("index")[0], 0)

	def cs(self, *args):
		"""Run code-search.py ARGS in the project; (exit code, stdout + stderr)."""
		r = subprocess.run([sys.executable, "-I", tkit.kit_path("code-search", folder=KIT)] + list(args), cwd=self.proj, env=self.env,
		                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
		return r.returncode, r.stdout

	def test_d1_dangling_link_does_not_stop_the_index(self):
		"""A dangling link with an indexed extension is skipped; the other files are indexed and a later class is found."""
		os.symlink("gone.py", os.path.join(self.proj, "a_dangling.py"))
		write(os.path.join(self.proj, "new.py"), "class NewOne:\n    pass\n")
		rc, out = self.cs("index")
		self.assertEqual(rc, 0, out)
		rc, out = self.cs("def", "NewOne")
		self.assertEqual(rc, 0, out)
		self.assertIn("NewOne", out)

	def test_d29_outline_of_a_source_file(self):
		"""`outline FILE.py` lists the file's symbols."""
		rc, out = self.cs("outline", "m.py")
		self.assertEqual(rc, 0, out)
		self.assertIn("bar", out)

	def test_d30_outline_keeps_the_dot_of_a_hidden_folder(self):
		"""`outline .github/x.yml` and `outline ./.github/x.yml` both find the file (no character strip of "./")."""
		for arg in (".github/x.yml", "./.github/x.yml"):
			rc, out = self.cs("outline", arg)
			self.assertEqual(rc, 0, arg + ": " + out)
			self.assertIn("widgetizer", out)


class DocSearch(unittest.TestCase):
	"""D3, D31 (doc-search.py)."""

	def ds(self, proj, env, *args):
		"""Start doc-search.py ARGS (not waited for)."""
		return subprocess.Popen([sys.executable, "-I", tkit.kit_path("doc-search", folder=KIT)] + list(args), cwd=proj, env=env,
		                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

	def test_d3_parallel_index_runs_keep_the_full_text_index_intact(self):
		"""Two index runs at the same time on an existing index leave an intact FTS table."""
		proj, state, rag = fresh("ds-proj"), fresh("ds-state"), fresh("ds-rag")
		env = env_for(proj, state, rag)
		db = os.path.join(rag, "docs.sqlite")
		write(os.path.join(proj, "docs", "first.md"), "# First\nx\n")
		first = self.ds(proj, env, "index", "--root", proj)	# the index exists before the parallel runs (its creation is a separate race)
		out = first.communicate(timeout=120)[0]
		self.assertEqual(first.returncode, 0, out)
		for rnd in range(3):
			for i in range(300):
				write(os.path.join(proj, "docs", "d%03d.md" % i), "# T%d\nalpha beta %d round%d\n## S\ngamma %d\n" % (i, i, rnd, rnd))
			procs = [self.ds(proj, env, "index", "--root", proj) for _ in range(2)]
			for p in procs:
				out = p.communicate(timeout=300)[0]
				self.assertEqual(p.returncode, 0, out)
			con = sqlite3.connect(db)
			try:
				con.execute("insert into fts(fts, rank) values('integrity-check', 1)")
			except sqlite3.DatabaseError as e:
				self.fail("round %d: FTS index damaged: %s" % (rnd, e))
			finally:
				con.close()

	def test_d31_plain_index_keeps_files_of_the_last_custom_glob(self):
		"""A plain `index` after `index --glob ...` still covers the remembered globs; --default-globs goes back to the defaults."""
		proj, state, rag = fresh("dg-proj"), fresh("dg-state"), fresh("dg-rag")
		env = env_for(proj, state, rag)
		write(os.path.join(proj, "docs", "a.md"), "# A\nx\n")
		write(os.path.join(proj, "notes", "n.txt"), "# N\nuniqueword\n")
		for args in (["index", "--root", proj, "--glob", "docs/*.md", "--glob", "notes/*.txt"], ["index"]):
			p = self.ds(proj, env, *args)
			out = p.communicate(timeout=60)[0]
			self.assertEqual(p.returncode, 0, out)
		con = sqlite3.connect(os.path.join(rag, "docs.sqlite"))
		self.assertIn("notes/n.txt", [r[0] for r in con.execute("select path from files")])
		con.close()
		p = self.ds(proj, env, "index", "--default-globs")
		out = p.communicate(timeout=60)[0]
		self.assertEqual(p.returncode, 0, out)
		con = sqlite3.connect(os.path.join(rag, "docs.sqlite"))
		self.assertNotIn("notes/n.txt", [r[0] for r in con.execute("select path from files")])
		con.close()


class Plugins(unittest.TestCase):
	"""D2, D17, D18, D20 (example plugins)."""

	def test_d17_host_telemetry_uses_the_state_folder_of_the_kit(self):
		"""A configuration file with a comment does not move the telemetry store under the kit folder."""
		proj, state = fresh("ht-proj"), fresh("ht-state")
		write(os.path.join(proj, "session-master-kit", "session-master-config.json"), '// a comment\n{"state_dir": %s}\n' % json.dumps(state))
		api = FakeApi(state, proj)
		saved = os.environ.pop("SMK_HOST_TELEMETRY_CACHE_DIR", None)
		try:
			load("host_telemetry_t256", os.path.join(kit_copy(), "plugins", "host_telemetry.py")).register(api)
			with contextlib.redirect_stdout(io.StringIO()):
				api.commands["host-telemetry"](["record"])
		finally:
			if saved is not None:
				os.environ["SMK_HOST_TELEMETRY_CACHE_DIR"] = saved
		self.assertTrue(os.path.isdir(os.path.join(state, "host-telemetry")), os.listdir(state))
		self.assertFalse(os.path.exists(os.path.join(proj, "session-master-kit", ".state")))

	def test_d18_cloud_guard_forms(self):
		"""Background, keyword, brace, negation, timeout and kubectl-change forms are blocked; `kubectl get` and an approved command pass."""
		api = FakeApi(fresh("cg-state"), fresh("cg-proj"))
		load("cloud_guard_t256", os.path.join(kit_copy(), "plugins", "cloud_guard.py")).register(api)
		check = api.checks[0]

		def verdict(cmd):
			"""The hook verdict for a Bash command."""
			return check("Bash", {"command": cmd}, {})
		for cmd in ("true & aws s3 rm x", "if true; then aws s3 rm x; fi", "for i in 1; do aws x; done", "timeout 5 aws x", "{ aws x; }",
		            "! aws x", "kubectl delete ns x"):
			self.assertIsNotNone(verdict(cmd), cmd)
		for cmd in ("kubectl get pods", "echo aws", "SMK_CLOUD_APPROVED=1 aws s3 ls"):
			self.assertIsNone(verdict(cmd), cmd)

	def test_d20_rag_index_checks_the_watcher_without_starting_python(self):
		"""With a live index-watch.py pid in the state file the plugin starts nothing."""
		pc = tkit.load("platform_compat", folder=kit_copy())
		# Use a live PID without racing a newly spawned process's command line.
		watcher = os.path.join(kit_copy(), "index-watch.py")
		pc.command_line_of = lambda pid: "python3\0-I\0" + watcher + "\0run\0"
		with patch.dict(sys.modules, smk_platform_compat=pc):
			state = fresh("ri-state")
			sf = os.path.join(state, "rag-index-watch.json")
			write(sf, json.dumps({"pid": os.getpid()}))
			mod = load("rag_index_t256", os.path.join(kit_copy(), "plugins", "rag_index.py"))
			calls = []
			mod.subprocess = type("S", (), {"run": staticmethod(lambda *a, **k: calls.append(a)), "DEVNULL": subprocess.DEVNULL})
			mod.ensure(10, sf)
			self.assertEqual(calls, [])
			pc.command_line_of = lambda pid: None  # no /proc or ps
			mod.ensure(10, sf)
			self.assertEqual(calls, [])
			write(sf, json.dumps({"pid": 2147483000}))
			mod.ensure(10, sf)
			self.assertEqual(len(calls), 1)


class Stats(unittest.TestCase):
	"""D11, D12, D27 (session-stats.py)."""

	@classmethod
	def setUpClass(cls):
		"""One project with a copy of the kit and the fixture transcripts."""
		cls.proj = fresh("st-proj")
		write(os.path.join(cls.proj, ".claude", "x"), "")
		tkit.copy_kit(os.path.join(cls.proj, "session-master-kit"), KIT, skip=("__pycache__", ".DS_Store", ".state", ))
		cls.td = fresh("st-transcripts")
		subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tests", "transcript_fixture.py"), cls.td, "90000"], check=True)

	def env(self, state, transcripts, **extra):
		"""The environment for session-stats.py and master.py."""
		env = env_for(self.proj, state, fresh("st-rag"))
		env.update(CLAUDE_TRANSCRIPTS_DIR=transcripts, HOME=self.proj, USERPROFILE=self.proj, CLAUDE_CONFIG_DIR=os.path.join(self.proj, ".claude"),
		           CODEX_HOME=os.path.join(self.proj, ".codex"), MASTER_NO_CAFFEINE="1", MASTER_NO_PLUGINS="1", CLAUDE_SESSION_PID=str(os.getpid()))
		env.update(extra)
		return env

	def run_script(self, script, env, *args):
		"""Run a kit script of the project copy; (exit code, stdout, stderr)."""
		r = subprocess.run([sys.executable, "-I", os.path.join(self.proj, "session-master-kit", script)] + list(args), cwd=self.proj, env=env,
		                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
		return r.returncode, r.stdout, r.stderr

	def test_d11_summary_and_backfill_after_archive(self):
		"""`summary` still works after `archive-state --only stats`, and `backfill` does not record the archived transcripts again."""
		state = fresh("st-state")
		env = self.env(state, self.td)
		self.assertEqual(self.run_script("session-stats.py", env, "record", "--all")[0], 0)
		rc, out, err = self.run_script("master.py", env, "archive-state", "--only", "stats", "--older-than", "1")
		self.assertEqual(rc, 0, out + err)
		rc, out, err = self.run_script("session-stats.py", env, "summary")
		self.assertEqual(rc, 0, err[-400:])
		self.assertEqual(self.run_script("session-stats.py", env, "backfill")[0], 0)
		with open(os.path.join(state, "session-stats.jsonl"), encoding="utf-8") as f:
			kinds = [json.loads(l).get("kind") for l in f if l.strip()]
		self.assertEqual([k for k in kinds if k != "archive_rollup"], [], kinds)

	def test_d12_synthetic_record_is_no_request(self):
		"""A trailing <synthetic> record neither counts as a request nor becomes the session's model."""
		tr = fresh("st-syn")
		real = {"type": "assistant", "timestamp": "2026-12-07T10:00:00.000Z", "message": {"id": "m1", "model": "claude-real", "content": [],
		        "usage": {"input_tokens": 10, "cache_read_input_tokens": 90000, "cache_creation_input_tokens": 0, "output_tokens": 5}}}
		syn = {"type": "assistant", "timestamp": "2026-12-07T10:01:00.000Z", "message": {"id": "m2", "model": "<synthetic>", "content": [],
		       "usage": {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0}}}
		write(os.path.join(tr, "s1.jsonl"), json.dumps(real) + "\n" + json.dumps(syn) + "\n")
		state = fresh("st-state")
		env = self.env(state, tr)
		self.assertEqual(self.run_script("session-stats.py", env, "record", "--all")[0], 0)
		with open(os.path.join(state, "session-stats.jsonl"), encoding="utf-8") as f:
			rows = [json.loads(l) for l in f if l.strip()]
		self.assertEqual([r["requests"] for r in rows], [1])
		self.assertEqual(rows[0]["model"], "claude-real")

	@unittest.skipIf(os.name == "nt", "TZ is not applied by the Windows runtime")
	def test_d27_days_cut_is_in_utc(self):
		"""`summary --days 1` includes a row from 23 hours ago in a time zone far ahead of UTC."""
		state = fresh("st-state")
		start = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(time.time() - 23 * 3600))
		row = {"kind": "session", "file": "x.jsonl", "start": start, "total_in": 10, "output": 5, "input": 10, "tools": {}, "biggest": [], "model": "m",
		       "requests": 1, "peak_context": 1, "base_context": 1}
		write(os.path.join(state, "session-stats.jsonl"), json.dumps(row) + "\n")
		rc, out, err = self.run_script("session-stats.py", self.env(state, self.td, TZ="Etc/GMT-14"), "summary", "--days", "1")
		self.assertEqual(rc, 0, err)
		self.assertIn("transcripts 1:", out)


class Helpers(unittest.TestCase):
	"""D13, D28, D39, D40, D42 (helper_llm, model_quality, providers)."""

	def test_d13_lock_of_a_killed_holder_is_taken_over(self):
		"""After the process that holds the `helper index` lock was killed, the next try_lock gets the lock."""
		state = fresh("hl-state")
		code = ("import importlib.util,sys\ns=importlib.util.spec_from_file_location('h',%r);m=importlib.util.module_from_spec(s);"
		        "s.loader.exec_module(m)\nprint(bool(m.try_lock(%r,86405.0)),flush=True);sys.stdin.read()" % (tkit.kit_path("helper_llm", folder=KIT), state))
		p = subprocess.Popen([sys.executable, "-I", "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		try:
			self.assertEqual(p.stdout.readline().strip(), "True")
			p.send_signal(signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM)
			p.wait()
		finally:
			p.kill()
			p.stdout.close()
		H = load("helper_llm_t256", tkit.kit_path("helper_llm", folder=KIT))
		self.assertTrue(H.try_lock(state, 60.0))

	def test_d28_model_with_a_tag_and_the_configured_store(self):
		"""`qwen3:8b` is one model name; the command line writes to the configured `model_quality.file`."""
		mq = load("model_quality_t256", tkit.kit_path("model_quality", folder=KIT))
		self.assertEqual(mq.normalize_models("qwen3:8b, ollama:qwen3:8b, claude:opus"),
		                 [{"provider": "", "model": "qwen3:8b", "role": ""}, {"provider": "ollama", "model": "qwen3:8b", "role": ""},
		                  {"provider": "claude", "model": "opus", "role": ""}])
		proj = fresh("mq-proj")
		write(os.path.join(proj, "session-master-kit", "session-master-config.json"), json.dumps({"model_quality": {"file": "custom-quality.jsonl"}}))
		env = env_for(proj, fresh("mq-state"), fresh("mq-rag"))
		r = subprocess.run([sys.executable, "-I", tkit.kit_path("model_quality", folder=KIT), "record", "7", "--models", "claude:opus", "--quality", "4"],
		                   cwd=proj, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
		self.assertEqual(r.returncode, 0, r.stderr)
		self.assertTrue(os.path.exists(os.path.join(proj, "custom-quality.jsonl")), os.listdir(proj))

	def test_d39_vanished_rollout_file(self):
		"""A dangling rollout file does not break the Codex probe (the sort by modification time skips it)."""
		P = load("session_master_providers_t256", tkit.kit_path("providers", folder=KIT))
		gpt = P.get_provider("gpt")
		home = fresh("gpt-home")
		os.makedirs(os.path.join(home, "sessions", "2026", "12", "15"))
		os.symlink("gone.jsonl", os.path.join(home, "sessions", "2026", "12", "15", "rollout-a.jsonl"))
		saved = os.environ.get("CODEX_HOME")
		os.environ["CODEX_HOME"] = home
		try:
			gpt._probe_codex_native({})
		finally:
			if saved is None:
				os.environ.pop("CODEX_HOME", None)
			else:
				os.environ["CODEX_HOME"] = saved

	def test_d40_codex_in_the_package_folders(self):
		"""`codex` is found in the package manager folders when PATH lacks it."""
		P = load("session_master_providers_t256c", tkit.kit_path("providers", folder=KIT))
		gpt = P.get_provider("gpt")
		pkg = fresh("pkg-bin")
		exe = os.path.join(pkg, "codex.exe" if os.name == "nt" else "codex")
		write(exe, "#!/bin/sh\nexit 0\n")
		os.chmod(exe, 0o755)
		seen = []
		PC = gpt.P.PC
		old_dirs, old_path, old_run = PC.PACKAGE_BIN_DIRS, os.environ.get("PATH"), gpt._with_codex_app_server
		PC.PACKAGE_BIN_DIRS = (pkg,)
		os.environ["PATH"] = fresh("empty-path")
		gpt._with_codex_app_server = lambda binary, request, timeout: seen.append(binary)
		gpt._CODEX_MODELS_CACHE = None
		try:
			gpt._probe_codex_models()
		finally:
			PC.PACKAGE_BIN_DIRS = old_dirs
			os.environ["PATH"] = old_path or ""
			gpt._with_codex_app_server = old_run
			gpt._CODEX_MODELS_CACHE = None
		self.assertEqual(seen, [exe])

	def test_d42_config_syntax_error_is_reported(self):
		"""A configuration file that cannot be parsed prints a warning on stderr (once) before the defaults apply."""
		P = load("session_master_providers_t256b", tkit.kit_path("providers", folder=KIT))
		proj = fresh("cfg-proj")
		write(os.path.join(proj, "session-master-kit", "session-master-config.json"), '{"a": ')
		err = io.StringIO()
		with contextlib.redirect_stderr(err):
			cfg = P.load_config(proj)
			P.load_config(proj)
		self.assertEqual(cfg, {})
		self.assertEqual(err.getvalue().count("not readable"), 1, err.getvalue())


class Suite(unittest.TestCase):
	"""D21, D22 (the suite itself)."""

	def test_every_builtin_command_has_a_help_entry(self):
		"""`master.py help CMD` knows each built-in command (master_plugins.BUILTIN_COMMANDS)."""
		code = ("import sys, io, contextlib; sys.path.insert(0, sys.argv[1]); import master\n"
		        "for c in sorted(master.BUILTIN_COMMANDS):\n"
		        "    with contextlib.redirect_stdout(io.StringIO()): r = master.help_command(c)\n"
		        "    if r: print(c)")
		r = subprocess.run([sys.executable, "-I", "-c", code, os.path.join(ROOT, "session-master-kit")], stdout=subprocess.PIPE,
		                   stderr=subprocess.PIPE, timeout=120)
		self.assertEqual((r.returncode, r.stdout.decode().split()), (0, []), r.stderr[-500:])

	def test_d22_every_test_file_is_listed_in_the_suite(self):
		"""The runner finds every default test exactly once, without an explicit suite."""
		directory = os.path.join(ROOT, "tests")
		out = subprocess.check_output([sys.executable, "-I", os.path.join(directory, "run-parallel.py"), "--list"], text=True)
		found = [line.split()[0] for line in out.splitlines()]
		expected = sorted(n for n in os.listdir(os.path.join(directory, "default")) if n.startswith("test") and n.endswith(".py"))
		self.assertTrue(expected)
		self.assertEqual(sorted(found), expected)


if __name__ == "__main__":
	unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-") and a != "-I"], verbosity=2)
