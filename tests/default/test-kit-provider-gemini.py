#!/usr/bin/env python3
"""providers/gemini.py behaviour (in-process, temp folders, fakes): CLI detection, `agy` lookup, `agy usage --json` parsing and its
on-disk cache (TTL, error cache, expired resets, unwritable state), the Antigravity log scan for HTTP 429 cooldowns, session discovery
(Antigravity brain folders, Gemini CLI chat files, subagent folding), hook payload recognition and normalisation, hook answers, the queued
nudges (expiry, limits, damaged file) and both transcript formats (damaged lines, missing fields). No network, no real CLI.
Usage: python3 -I test-kit-provider-gemini.py [KIT_ROOT]"""
import atexit
import hashlib, importlib.util, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
import contextlib
from unittest import mock
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else Path(__file__).resolve().parents[2]
TMP = tempfile.mkdtemp(prefix="kitgemini-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)  # also after a failed run
HOME = os.path.join(TMP, "home")
os.makedirs(os.path.join(TMP, "nobin"))
os.makedirs(HOME)
os.environ["SESSION_MASTER_DIR"] = os.path.join(TMP, "state")
os.environ["HOME"] = HOME
os.environ["USERPROFILE"] = HOME
os.environ["PATH"] = os.path.join(TMP, "nobin")	# no agy / gemini CLI is found
for _k in ("AGY_BIN", "GEMINI_HOME", "ANTIGRAVITY_BRAIN_DIR", "GEMINI_TRANSCRIPTS_DIR", "GEMINI_CLI_TRANSCRIPTS_DIR", "SMK_QUOTA_CACHE_ONLY"):
	os.environ.pop(_k, None)
Q = tkit.load_path("kit_provider_quota_gem", tkit.kit_path("provider_quota", root=ROOT), register=True)
G = Q.P.get_provider("gemini")
NOW = 1_800_000_000.0
STATE = os.path.join(TMP, "state-dir")


def tearDownModule():
	"""Remove the temp folder."""
	shutil.rmtree(TMP, ignore_errors=True)


def write(path, text, mtime=None):
	"""Write TEXT (bytes pass through) into PATH, creating folders; set the modification time when given."""
	os.makedirs(os.path.dirname(path), exist_ok=True)
	with open(path, "wb" if isinstance(text, bytes) else "w", **({} if isinstance(text, bytes) else {"encoding": "utf-8"})) as f:
		f.write(text)
	if mtime is not None:
		os.utime(path, (mtime, mtime))
	return path


def say(func, *args, **kw):
	"""Run FUNC and return (its result, what it printed)."""
	out = io.StringIO()
	with contextlib.redirect_stdout(out):
		rc = func(*args, **kw)
	return rc, out.getvalue()


def doc(buckets, name="Gemini Models"):
	"""An `agy usage --json` document with one group."""
	return {"command": {"data": {"groups": [{"name": name, "buckets": buckets}]}}}


class Env(unittest.TestCase):
	"""Base: clean environment overrides, state folder and quota mode per test."""

	def setUp(self):
		"""Reset the folders and variables the provider reads."""
		for k in ("AGY_BIN", "GEMINI_HOME", "ANTIGRAVITY_BRAIN_DIR", "GEMINI_TRANSCRIPTS_DIR", "GEMINI_CLI_TRANSCRIPTS_DIR", "SMK_QUOTA_CACHE_ONLY"):
			os.environ.pop(k, None)
		Q.set_cache_only(False)
		shutil.rmtree(os.path.join(HOME, ".gemini"), ignore_errors=True)
		shutil.rmtree(STATE, ignore_errors=True)
		self.addCleanup(Q.set_cache_only, False)

	def fake_bin(self, name="agy"):
		"""Create an executable-looking file and return its path."""
		p = write(os.path.join(TMP, "bins", name), "#!/bin/sh\n")
		os.chmod(p, 0o755)
		return p


class Basics(Env):
	"""Detection and small lookups."""

	def test_detect_cmd(self):
		"""The CLI names, node / bun running a gemini or antigravity script, and python scripts with those stems."""
		self.assertTrue(G.detect_cmd("agy", [], ""))
		self.assertTrue(G.detect_cmd("antigravity", [], ""))
		self.assertTrue(G.detect_cmd("node", ["/usr/lib/node_modules/@google/gemini-cli/dist/index.js"], ""))
		self.assertTrue(G.detect_cmd("bun", ["/opt/gemini.mjs"], ""))
		self.assertTrue(G.detect_cmd("node", ["/opt/antigravity"], ""))
		self.assertTrue(G.detect_cmd("python3", [], "gemini-cli"))
		self.assertFalse(G.detect_cmd("node", ["/opt/app/server.js"], ""))
		self.assertFalse(G.detect_cmd("python", [], "other"))
		self.assertFalse(G.detect_cmd("bash", ["gemini"], "gemini"))

	def test_host_detected(self):
		"""Antigravity needs agy or antigravity on PATH; the Gemini CLI its program, or without agy a ~/.gemini folder."""
		self.assertFalse(G.host_detected("antigravity"))
		self.assertFalse(G.host_detected("gemini-cli"))
		os.makedirs(os.path.join(HOME, ".gemini"))
		self.assertTrue(G.host_detected("gemini-cli"))
		self.assertFalse(G.host_detected("antigravity"))
		with mock.patch.object(shutil, "which", lambda n: "/x/antigravity" if n == "antigravity" else None):
			self.assertTrue(G.host_detected("antigravity"))
		with mock.patch.object(shutil, "which", lambda n: "/x/agy" if n == "agy" else None):
			self.assertFalse(G.host_detected("gemini-cli"), "agy keeps its data in ~/.gemini")
		with mock.patch.object(shutil, "which", lambda n: "/x/" + n if n in ("agy", "gemini") else None):
			self.assertTrue(G.host_detected("gemini-cli"))

	def test_installed_program(self):
		"""Host detection, the agy lookup and the one-shot sub-agent command agree on which program is there."""
		suffix = ".cmd" if os.name == "nt" else ""
		inside = os.path.join(".gemini", "bin", "agy")
		for n, (on_path, in_home, antigravity, cli, command) in enumerate((
				(("agy",), False, True, False, "agy -p"),
				(("gemini",), False, False, True, "gemini -p"),
				(("agy", "gemini"), False, True, True, "agy -p"),
				(("antigravity",), False, True, False, ""),
				((), False, False, True, ""),
				((), True, True, False, "home"),
				(("gemini",), True, True, True, "home"))):
			base = os.path.join(TMP, "machine-%d" % n)
			home, path = os.path.join(base, "home"), os.path.join(base, "bin")
			os.makedirs(os.path.join(home, ".gemini"))
			os.makedirs(path)
			files = [os.path.join(path, name + suffix) for name in on_path]
			if in_home:
				files.append(os.path.join(home, inside + suffix))
			for file in files:
				write(file, "x")
				os.chmod(file, 0o755)
			with mock.patch.dict(os.environ, {"PATH": path, "HOME": home, "USERPROFILE": home}):
				case = (on_path, in_home)
				self.assertEqual(bool(G.host_detected("antigravity")), antigravity, case)
				self.assertEqual(bool(G.host_detected("gemini-cli")), cli, case)
				if command == "home":
					found = G._find_agy_bin()
					self.assertTrue(found.startswith(home), case)
					command = Q.P.PC.quote_arg(found) + " -p"
				self.assertEqual(G.SUBAGENT_CLI, command, case)
				self.assertNotIn("subagent_cli", Q.P._metadata(G), case)	# looked up when asked, never kept from the import

	def test_the_provider_policy_names_the_subagent_command(self):
		"""The command is looked up when the notice is made: PROVIDER_METADATA, filled at import, does not hold it."""
		from smk.hooks import main_context
		agy = write(os.path.join(TMP, "policy", "agy"), "x")
		os.chmod(agy, 0o755)
		settings = {"general_settings": {"follow_master_only": False, "enabled_providers": ["gemini", "claude"]}}
		with mock.patch.dict(os.environ, AGY_BIN=agy), mock.patch.object(main_context, "_FULL_CFG", settings), \
		     mock.patch.object(main_context, "STATE", STATE), mock.patch.object(main_context, "_load_provider_quota", return_value=None):
			notice = main_context.provider_policy_notice()
		self.assertIn("cli: `%s -p`" % Q.P.PC.quote_arg(agy), notice)

	def test_skill_label(self):
		"""The takeover skill names Antigravity first."""
		self.assertEqual(G.SKILL_LABEL, "Antigravity / Gemini CLI")

	def test_hook_file(self):
		"""The Gemini CLI has its own settings file; every other host uses the default hooks file."""
		self.assertEqual(G.hook_file("gemini-cli"), ".gemini/settings.json")
		self.assertEqual(G.hook_file("antigravity"), G.HOOKS_FILE)
		self.assertEqual(G.hook_file("unknown"), G.HOOKS_FILE)

	def test_rate_limit_paths_follow_gemini_home(self):
		"""Transcripts are searched below $GEMINI_HOME, else below ~/.gemini."""
		a = write(os.path.join(TMP, "gh", "antigravity", "brain", "c1", ".system_generated", "logs", "transcript.jsonl"), "")
		os.environ["GEMINI_HOME"] = os.path.join(TMP, "gh")
		self.assertEqual(G.rate_limit_paths(NOW), [a])
		del os.environ["GEMINI_HOME"]
		self.assertEqual(G.rate_limit_paths(NOW), [])
		b = write(os.path.join(HOME, ".gemini", "antigravity", "brain", "c2", ".system_generated", "logs", "transcript.jsonl"), "")
		self.assertEqual([os.path.normpath(p) for p in G.rate_limit_paths(NOW)], [b])

	def test_quota_resets_ok(self):
		"""A reset between the fetch and now, a non-number, a non-positive or infinite epoch, or a non-list makes the data stale."""
		ok = lambda eps: G.quota_resets_ok({"reset_epochs": eps, "fetched_at": 100.0}, 200.0)
		self.assertTrue(ok([]))
		self.assertTrue(ok([50.0]))	# reset before the fetch: already reflected
		self.assertTrue(ok([250.0]))	# reset still in the future
		self.assertFalse(ok([150.0]))
		self.assertFalse(ok([200.0]))
		self.assertFalse(ok(["150"]))
		self.assertFalse(ok([0]))
		self.assertFalse(ok([-5]))
		self.assertFalse(ok([float("inf")]))
		self.assertFalse(ok([None]))
		self.assertFalse(ok("soon"))
		self.assertTrue(G.quota_resets_ok({"fetched_at": 1}, 2))	# no key = no resets

	def test_glog_epoch(self):
		"""A glog stamp becomes an epoch of the current year; impossible dates give None; near New Year the previous year is used."""
		self.assertIsNone(G._parse_glog_epoch("13", "01", "00", "00", "00", NOW))
		self.assertIsNone(G._parse_glog_epoch("02", "30", "00", "00", "00", NOW))
		self.assertIsNone(G._parse_glog_epoch("xx", "01", "00", "00", "00", NOW))
		jan1 = time.mktime((2027, 1, 1, 0, 30, 0, 0, 0, -1))
		dec31 = G._parse_glog_epoch("12", "31", "23", "00", "00", jan1)
		self.assertEqual(time.localtime(dec31).tm_year, 2026)
		self.assertLess(dec31, jan1)
		same = G._parse_glog_epoch("01", "01", "00", "10", "00", jan1)
		self.assertEqual(time.localtime(same).tm_year, 2027)


class FindAgy(Env):
	"""_find_agy_bin: AGY_BIN switch-off words, a given path, GEMINI_HOME isolation, PATH."""

	def test_agy_bin_off_words(self):
		"""An empty, 0, none, false or off AGY_BIN switches the lookup off."""
		for v in ("", "0", "None", "FALSE", " off ", "  "):
			os.environ["AGY_BIN"] = v
			self.assertIsNone(G._find_agy_bin(), v)

	def test_agy_bin_path(self):
		"""AGY_BIN must name an existing executable file; a missing file or a folder gives None; ~ is expanded."""
		p = self.fake_bin()
		os.environ["AGY_BIN"] = p
		self.assertEqual(G._find_agy_bin(), p)
		os.environ["AGY_BIN"] = os.path.join(TMP, "bins", "missing")
		self.assertIsNone(G._find_agy_bin())
		os.environ["AGY_BIN"] = os.path.join(TMP, "bins")
		self.assertIsNone(G._find_agy_bin())
		if os.name == "posix":
			os.chmod(p, 0o644)
			os.environ["AGY_BIN"] = p
			self.assertIsNone(G._find_agy_bin())	# not executable
			os.chmod(p, 0o755)
		os.environ["AGY_BIN"] = p
		self.assertEqual(G._find_agy_bin(), p)

	def test_gemini_home_isolation(self):
		"""With GEMINI_HOME set only $GEMINI_HOME/bin is searched (an agy in ~/.gemini/bin is ignored)."""
		suffix = ".exe" if os.name == "nt" else ""
		write(os.path.join(HOME, ".gemini", "bin", "agy" + suffix), "x")
		os.chmod(os.path.join(HOME, ".gemini", "bin", "agy" + suffix), 0o755)
		self.assertIsNotNone(G._find_agy_bin())	# default search finds ~/.gemini/bin
		os.environ["GEMINI_HOME"] = os.path.join(TMP, "isolated")
		self.assertIsNone(G._find_agy_bin())
		write(os.path.join(TMP, "isolated", "bin", "agy" + suffix), "x")
		os.chmod(os.path.join(TMP, "isolated", "bin", "agy" + suffix), 0o755)
		self.assertTrue(G._find_agy_bin().startswith(os.path.join(TMP, "isolated")))


class UsageJson(Env):
	"""_parse_agy_usage_json."""

	def parse(self, raw):
		"""Parse RAW at NOW."""
		return G._parse_agy_usage_json(Q, raw, NOW)

	def test_unusable_text(self):
		"""Empty, brace-less, broken, non-object and shapeless documents give None."""
		for raw in (None, "", "   ", "no json here", "{broken", "[1, 2]", "x [1]", "{}", '{"command": 5}', '{"command": {"data": 5}}',
				'{"command": {"data": {"groups": []}}}', '{"command": {"data": {"groups": "x"}}}'):
			self.assertIsNone(self.parse(raw), raw)

	def test_text_before_the_json(self):
		"""Banner text before the first brace is skipped."""
		raw = "agy 1.2\n" + json.dumps(doc([{"id": "g", "remaining_fraction": 0.5}]))
		self.assertEqual(self.parse(raw)["remaining_pct"], 50.0)

	def test_group_choice(self):
		"""The group named Gemini (or with gemini buckets) wins; a single other group is taken; several unrelated groups give None."""
		other = {"name": "Claude", "buckets": [{"id": "c", "remaining_fraction": 0.1}]}
		by_bucket = {"name": "Models", "buckets": [{"id": "Gemini-Pro", "remaining_fraction": 0.7}]}
		d = {"command": {"data": {"groups": [other, by_bucket]}}}
		self.assertEqual(self.parse(json.dumps(d))["remaining_pct"], 70.0)
		self.assertEqual(self.parse(json.dumps({"command": {"data": {"groups": [other]}}}))["remaining_pct"], 10.0)
		two = {"command": {"data": {"groups": [other, {"name": "Other", "buckets": []}]}}}
		self.assertIsNone(self.parse(json.dumps(two)))
		junk = {"command": {"data": {"groups": ["x", None, {"name": "gemini", "buckets": [{"id": "a", "remaining_fraction": 1}]}]}}}
		self.assertEqual(self.parse(json.dumps(junk))["remaining_pct"], 100.0)

	def test_single_non_dict_group(self):
		"""A lone group that is not an object gives None."""
		self.assertIsNone(self.parse(json.dumps({"command": {"data": {"groups": ["x"]}}})))

	def test_bucket_values(self):
		"""Fractions are clamped to 0-100, percent strings are read, junk buckets are skipped, no usable bucket gives None."""
		d = doc([
			{"id": "a", "remaining_fraction": 1.7},
			{"id": "b", "remaining_pct": "25"},
			{"id": "c", "remaining_pct": "abc"},
			{"id": "d", "remaining_fraction": "bad"},
			{"id": "e"},
			"not a bucket",
			{"id": "f", "remaining_fraction": -3},
		])
		p = self.parse(json.dumps(d))
		self.assertEqual([w["slot"] for w in p["windows"]], ["a", "b", "f"])
		self.assertEqual([w["remaining_pct"] for w in p["windows"]], [100.0, 25.0, 0.0])
		self.assertEqual([w["used_pct"] for w in p["windows"]], [0.0, 75.0, 100.0])
		self.assertEqual(p["remaining_pct"], 0.0)
		self.assertIsNone(self.parse(json.dumps(doc([{"id": "e"}, {"id": "c", "remaining_pct": "abc"}]))))
		self.assertIsNone(self.parse(json.dumps(doc([]))))

	def test_best_window_and_detail(self):
		"""The lowest remaining percentage wins, the weekly window on a tie; the detail lists every window; the epochs are returned separately."""
		d = doc([
			{"id": "five", "window": "5h", "remaining_fraction": 0.4, "reset_time": NOW + 60},
			{"id": "week", "window": "weekly", "remaining_fraction": 0.4, "resets_at": NOW + 600},
			{"id": "x", "remaining_fraction": 0.9},
		], name="  Gemini Pro  ")
		p = self.parse(json.dumps(d))
		self.assertEqual(p["window"], "weekly")
		self.assertEqual(p["source"], "agy-usage")
		self.assertEqual(p["_reset_epochs"], [NOW + 60, NOW + 600])
		self.assertTrue(p["detail"].startswith("Antigravity (Gemini Pro) · 5h: 60% used (40% left)"))
		self.assertIn("x: 10% used (90% left)", p["detail"])
		self.assertNotIn("resets_epoch", p["windows"][0])
		self.assertEqual(p["windows"][2]["resets_at"], "")
		self.assertEqual(p["resets_at"], p["windows"][1]["resets_at"])

	def test_group_without_name(self):
		"""A nameless group is shown as Gemini Models."""
		d = {"command": {"data": {"groups": [{"buckets": [{"id": "gemini-1", "remaining_fraction": 0.5}]}]}}}
		self.assertIn("Antigravity (Gemini Models)", self.parse(json.dumps(d))["detail"])


class UsageProbe(Env):
	"""_probe_gemini_agy_usage: cache, errors, timeouts, unwritable state."""

	def setUp(self):
		"""A fake agy file and a counter of subprocess runs."""
		super().setUp()
		self.agy = self.fake_bin()
		os.environ["AGY_BIN"] = self.agy
		self.calls = []
		self.stdout = json.dumps(doc([{"id": "g", "window": "5h", "remaining_fraction": 0.6, "reset_time": NOW + 1000}]))
		self.rc = 0
		self.raises = None

	def run_probe(self, now=NOW, **kw):
		"""Call the probe with subprocess.run faked."""
		def fake_run(argv, **k):
			"""Record the call; raise or return the prepared result."""
			self.calls.append((argv, k))
			if self.raises:
				raise self.raises
			return subprocess.CompletedProcess(argv, self.rc, self.stdout, "")
		kw.setdefault("state_dir", STATE)
		with mock.patch.object(subprocess, "run", fake_run):
			return G._probe_gemini_agy_usage(Q, now=now, **kw)

	def cache(self):
		"""The cache file content."""
		with open(os.path.join(STATE, "agy-usage-cache.json"), encoding="utf-8") as f:
			return json.load(f)

	def test_no_agy(self):
		"""No agy binary gives None without running anything."""
		os.environ["AGY_BIN"] = "off"
		self.assertIsNone(self.run_probe())
		self.assertEqual(self.calls, [])

	def test_fresh_run_writes_cache_and_uses_it(self):
		"""The first call runs `agy usage --json` with a 10 s timeout and caches; the second within the TTL does not run it."""
		p = self.run_probe()
		self.assertEqual(p["remaining_pct"], 60.0)
		self.assertNotIn("_reset_epochs", p)
		self.assertEqual(self.calls[0][0], [self.agy, "usage", "--json"])
		self.assertEqual(self.calls[0][1]["timeout"], 10)
		c = self.cache()
		self.assertEqual(c["reset_epochs"], [NOW + 1000])
		self.assertEqual(c["agy_bin"], self.agy)
		again = self.run_probe(now=NOW + 60)
		self.assertEqual(again, p)
		self.assertEqual(len(self.calls), 1)
		self.run_probe(now=NOW + 500)	# older than the 120 s TTL
		self.assertEqual(len(self.calls), 2)

	def test_force_refresh_and_zero_ttl(self):
		"""force_refresh and a zero TTL skip the cache."""
		self.run_probe()
		self.run_probe(now=NOW + 1, force_refresh=True)
		self.assertEqual(len(self.calls), 2)
		self.run_probe(now=NOW + 2, config={"provider_quotas": {"agy_cache_ttl_seconds": 0}})
		self.assertEqual(len(self.calls), 3)

	def test_ttl_setting(self):
		"""A longer configured TTL keeps the cache longer; a text TTL falls back to 120 s; a negative TTL counts as 0."""
		self.run_probe()
		long_cfg = {"provider_quotas": {"agy_cache_ttl_seconds": 3000}}
		self.run_probe(now=NOW + 900, config=long_cfg)
		self.assertEqual(len(self.calls), 1)
		self.run_probe(now=NOW + 500, config={"provider_quotas": {"agy_cache_ttl_seconds": "soon"}})
		self.assertEqual(len(self.calls), 2)
		self.run_probe(now=NOW + 501, config={"provider_quotas": {"agy_cache_ttl_seconds": -9}})
		self.assertEqual(len(self.calls), 3)
		self.run_probe(now=NOW + 502, config={"provider_quotas": "not a dict"})
		self.assertEqual(len(self.calls), 3)	# default TTL, cache fresh

	def test_reset_inside_cache_age_refetches(self):
		"""A reset that fell between the fetch and now invalidates the cache even inside the TTL."""
		self.run_probe()
		self.run_probe(now=NOW + 1001, config={"provider_quotas": {"agy_cache_ttl_seconds": 5000}})
		self.assertEqual(len(self.calls), 2)

	def test_cache_of_another_binary_or_damaged(self):
		"""A cache that names another agy, is not an object, or is not JSON is ignored."""
		self.run_probe()
		write(os.path.join(STATE, "agy-usage-cache.json"), json.dumps({"agy_bin": "/other/agy", "fetched_at": NOW, "probe": {"remaining_pct": 1}}))
		self.assertEqual(self.run_probe(now=NOW + 1)["remaining_pct"], 60.0)
		write(os.path.join(STATE, "agy-usage-cache.json"), "[1, 2]")
		self.run_probe(now=NOW + 2)
		write(os.path.join(STATE, "agy-usage-cache.json"), "{torn")
		self.run_probe(now=NOW + 3)
		self.assertEqual(len(self.calls), 4)
		self.assertEqual(self.cache()["probe"]["remaining_pct"], 60.0)

	def test_future_dated_cache_is_not_used(self):
		"""A cache stamped after now (clock moved back) is refetched."""
		self.run_probe(now=NOW + 5000)
		self.run_probe(now=NOW)
		self.assertEqual(len(self.calls), 2)

	def test_failed_run_caches_an_error_briefly(self):
		"""A failing agy returns None and the error is remembered for at most 30 s."""
		self.rc = 1
		self.assertIsNone(self.run_probe())
		self.assertTrue(self.cache()["error"])
		self.assertIsNone(self.run_probe(now=NOW + 10))
		self.assertEqual(len(self.calls), 1)
		self.assertIsNone(self.run_probe(now=NOW + 31))
		self.assertEqual(len(self.calls), 2)
		self.rc = 0
		self.assertEqual(self.run_probe(now=NOW + 100)["remaining_pct"], 60.0)

	def test_timeout_missing_output_and_bad_json(self):
		"""A timeout, an OS error, empty output and unparsable output all give None and an error entry."""
		self.raises = subprocess.TimeoutExpired("agy", 10)
		self.assertIsNone(self.run_probe())
		self.raises = OSError("gone")
		self.assertIsNone(self.run_probe(now=NOW + 100))
		self.raises = None
		self.stdout = "  \n"
		self.assertIsNone(self.run_probe(now=NOW + 200))
		self.stdout = "{broken"
		self.assertIsNone(self.run_probe(now=NOW + 300))
		self.assertEqual(len(self.calls), 4)
		self.assertTrue(self.cache()["error"])

	def test_cache_only_mode(self):
		"""Cache-only mode never runs agy; it serves a cache up to 30 minutes old and ignores the error cache."""
		self.run_probe()
		Q.set_cache_only(True)
		self.assertEqual(self.run_probe(now=NOW + 900)["remaining_pct"], 60.0)	# older than the TTL, within the cache-only limit
		self.assertIsNone(self.run_probe(now=NOW + 5000))
		self.assertEqual(len(self.calls), 1)
		Q.set_cache_only(False)
		os.environ["SMK_QUOTA_CACHE_ONLY"] = "1"
		self.assertIsNone(self.run_probe(now=NOW + 5000, state_dir=os.path.join(TMP, "empty-state")))
		self.assertEqual(len(self.calls), 1)

	def test_cache_only_with_zero_ttl_still_reads_the_cache(self):
		"""With a zero TTL a cache-only hook still reads the cache; a normal call does not."""
		self.run_probe()
		cfg = {"provider_quotas": {"agy_cache_ttl_seconds": 0}}
		Q.set_cache_only(True)
		self.assertIsNotNone(self.run_probe(now=NOW + 5, config=cfg))
		self.assertEqual(len(self.calls), 1)

	def test_without_state_dir(self):
		"""Without a state folder nothing is cached and the helper key is removed from the answer."""
		p = self.run_probe(state_dir=None)
		self.assertEqual(p["remaining_pct"], 60.0)
		self.assertNotIn("_reset_epochs", p)
		self.run_probe(state_dir=None)
		self.assertEqual(len(self.calls), 2)

	def test_unwritable_state_dir(self):
		"""A state folder that cannot be created still returns the probe without the helper key."""
		blocker = write(os.path.join(TMP, "blocker"), "file")
		p = self.run_probe(state_dir=os.path.join(blocker, "sub"))
		self.assertEqual(p["remaining_pct"], 60.0)
		self.assertNotIn("_reset_epochs", p)

	def test_error_with_bad_epoch_in_cache_is_ignored(self):
		"""A cache with a non-number fetched_at is treated as damaged and refetched."""
		write(os.path.join(STATE, "agy-usage-cache.json"), json.dumps({"agy_bin": self.agy, "fetched_at": "yesterday", "probe": {"x": 1}}))
		self.run_probe()
		self.assertEqual(len(self.calls), 1)


class NativeLog(Env):
	"""_probe_gemini_native on glog files."""

	def setUp(self):
		"""GEMINI_HOME with a log folder."""
		super().setUp()
		self.home = os.path.join(TMP, "gh")
		shutil.rmtree(self.home, ignore_errors=True)
		os.environ["GEMINI_HOME"] = self.home
		self.now = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))

	def log(self, lines, name="cli-1.log", mtime=None):
		"""Write glog LINES to a cli log."""
		return write(os.path.join(self.home, "antigravity", "log", name), "\n".join(lines) + "\n", mtime)

	def test_no_logs(self):
		"""No log folder, no files, and a log without errors all give None."""
		self.assertIsNone(G._probe_gemini_native(Q, now=self.now))
		self.log(["I0615 11:00:00.123 streamGenerateContent ok", "junk line"])
		self.assertIsNone(G._probe_gemini_native(Q, now=self.now))

	def test_active_cooldown_with_reset_time(self):
		"""A 429 with `Resets in 1h 30m 5s` in the future is an active cooldown with remaining 0 and the reset time."""
		self.log(["E0615 11:30:00.5 HTTP 429 RESOURCE_EXHAUSTED Resets in 1h 30m 5s"])
		p = G._probe_gemini_native(Q, now=self.now)
		self.assertEqual(p["remaining_pct"], 0.0)
		self.assertEqual(p["window"], "rolling")
		self.assertEqual(p["source"], "antigravity-log")
		self.assertIn("resets 2026-06-15 13:00", p["detail"])
		self.assertEqual(p["resets_at"], "2026-06-15 13:00")

	def test_reset_in_minutes_only(self):
		"""`Resets in 45m` works without hours or seconds."""
		self.log(["W0615 11:50:00 Individual quota reached. Resets in 45m"])
		p = G._probe_gemini_native(Q, now=self.now)
		self.assertEqual(p["remaining_pct"], 0.0)
		self.assertIn("resets 2026-06-15 12:35", p["detail"])

	def test_error_without_reset_time(self):
		"""Without a reset time a 429 counts as active for one hour only."""
		self.log(["E0615 11:30:00 HTTP 429"])
		p = G._probe_gemini_native(Q, now=self.now)
		self.assertEqual(p["detail"], "Antigravity quota reached (429)")
		self.assertEqual(p["resets_at"], "")
		self.log(["E0615 10:30:00 HTTP 429"])
		note = G._probe_gemini_native(Q, now=self.now)
		self.assertIn("recovered_note", note)
		self.assertNotIn("remaining_pct", note)

	def test_empty_reset_phrase_is_no_reset(self):
		"""`Resets in` followed by nothing counts as no reset time."""
		self.log(["E0615 11:50:00 RESOURCE_EXHAUSTED Resets in later"])
		p = G._probe_gemini_native(Q, now=self.now)
		self.assertEqual(p["resets_at"], "")

	def test_recovered_by_a_later_request(self):
		"""A successful request after the 429 turns the cooldown into a note; an older success does not."""
		self.log(["E0615 11:30:00 HTTP 429 Resets in 2h", "I0615 11:40:00 POST streamGenerateContent"])
		p = G._probe_gemini_native(Q, now=self.now)
		self.assertIn("recovered_note", p)
		self.assertIn("Last 429 reset", p["recovered_note"])
		self.log(["I0615 11:00:00 generateContent", "E0615 11:30:00 HTTP 429 Resets in 2h"])
		self.assertEqual(G._probe_gemini_native(Q, now=self.now)["remaining_pct"], 0.0)

	def test_old_error_is_forgotten(self):
		"""A 429 older than a day gives None."""
		self.log(["E0614 09:00:00 HTTP 429"])
		self.assertIsNone(G._probe_gemini_native(Q, now=self.now))

	def test_latest_error_wins(self):
		"""Of two errors the later one decides the reset time, wherever it stands in the file."""
		self.log(["E0615 11:50:00 HTTP 429 Resets in 1h", "E0615 11:00:00 HTTP 429 Resets in 5m"])
		p = G._probe_gemini_native(Q, now=self.now)
		self.assertEqual(p["resets_at"], "2026-06-15 12:50")

	def test_cli_link_and_newest_two_logs(self):
		"""cli.log is used when no cli-*.log exists; only the two newest cli-*.log files are read."""
		write(os.path.join(self.home, "antigravity", "cli.log"), "E0615 11:55:00 HTTP 429\n")
		self.assertEqual(G._probe_gemini_native(Q, now=self.now)["remaining_pct"], 0.0)
		shutil.rmtree(os.path.join(self.home, "antigravity"))
		self.log(["E0615 11:55:00 HTTP 429"], "cli-old.log", self.now - 300)
		self.log(["I0615 11:00:00 generateContent"], "cli-b.log", self.now - 200)
		self.log(["I0615 11:00:00 generateContent"], "cli-c.log", self.now - 100)
		self.assertIsNone(G._probe_gemini_native(Q, now=self.now))	# the error file is the third newest

	def test_unreadable_and_bad_lines(self):
		"""A log that is a folder is skipped; lines with impossible dates are ignored."""
		os.makedirs(os.path.join(self.home, "antigravity", "log", "cli-dir.log"))
		self.log(["E1399 11:55:00 HTTP 429", "E0615 11:55:00 HTTP 429"], "cli-ok.log")
		self.assertEqual(G._probe_gemini_native(Q, now=self.now)["remaining_pct"], 0.0)
		os.remove(os.path.join(self.home, "antigravity", "log", "cli-ok.log"))
		self.assertIsNone(G._probe_gemini_native(Q, now=self.now))

	def test_big_log_reads_only_the_tail(self):
		"""Only the last 512 KiB are read: an error in the first part of a big log is not seen."""
		filler = ["I0615 11:00:00 noise " + "x" * 80] * 7000
		self.log(["E0615 11:55:00 HTTP 429"] + filler)
		self.assertIsNone(G._probe_gemini_native(Q, now=self.now))
		self.log(filler + ["E0615 11:55:00 HTTP 429"])
		self.assertEqual(G._probe_gemini_native(Q, now=self.now)["remaining_pct"], 0.0)


class QuotaNative(Env):
	"""quota_native chooses between agy usage, the log and the transcript scan."""

	def setUp(self):
		"""Fakes for the three sources."""
		super().setUp()
		self.quota = mock.Mock()
		self.quota._probe_recent_rate_limit_errors.return_value = {"remaining_pct": 5.0, "source": "scan"}

	def run_native(self, usage, native):
		"""Call quota_native with the two probes patched."""
		with mock.patch.object(G, "_probe_gemini_agy_usage", return_value=usage), mock.patch.object(G, "_probe_gemini_native", return_value=native):
			return G.quota_native(self.quota, STATE, {}, NOW)

	def test_agy_usage_first(self):
		"""An agy answer wins and the other sources are not asked."""
		self.assertEqual(self.run_native({"remaining_pct": 10}, {"remaining_pct": 0.0}), ({"remaining_pct": 10}, ""))
		self.quota._probe_recent_rate_limit_errors.assert_not_called()

	def test_log_with_remaining_percent(self):
		"""Without agy the log answer counts when it has a remaining percentage."""
		self.assertEqual(self.run_native(None, {"remaining_pct": 0.0})[0], {"remaining_pct": 0.0})

	def test_recovered_note_goes_with_the_scan(self):
		"""A recovered note is returned next to the transcript scan answer."""
		probe, note = self.run_native(None, {"recovered_note": "Last 429 reset X"})
		self.assertEqual(probe["source"], "scan")
		self.assertEqual(note, "Last 429 reset X")
		self.quota._probe_recent_rate_limit_errors.assert_called_with("gemini", now=NOW)

	def test_nothing_at_all(self):
		"""A non-dict log answer and an empty dict fall through to the scan."""
		self.assertEqual(self.run_native(None, None)[1], "")
		self.assertEqual(self.run_native(None, {})[0]["source"], "scan")
		self.quota._probe_recent_rate_limit_errors.return_value = None
		self.assertEqual(self.run_native(None, "bad"), (None, ""))


class Discover(Env):
	"""Session discovery."""

	def brain(self, root, cid, text):
		"""Write an Antigravity transcript."""
		return write(os.path.join(root, cid, ".system_generated", "logs", "transcript.jsonl"), text)

	def test_brain_dirs(self):
		"""The environment override wins (GEMINI_TRANSCRIPTS_DIR too, ANTIGRAVITY_BRAIN_DIR first); otherwise only existing folders are listed."""
		self.assertEqual(G._brain_dirs(), [])
		os.makedirs(os.path.join(HOME, ".gemini", "antigravity-cli", "brain"))
		os.makedirs(os.path.join(HOME, ".gemini", "antigravity", "brain"))
		self.assertEqual([os.path.basename(os.path.dirname(d)) for d in G._brain_dirs()], ["antigravity", "antigravity-cli"])
		os.environ["GEMINI_TRANSCRIPTS_DIR"] = "/b/one"
		self.assertEqual(G._brain_dirs(), ["/b/one"])
		os.environ["ANTIGRAVITY_BRAIN_DIR"] = "/b/two"
		self.assertEqual(G._brain_dirs(), ["/b/two"])

	def test_cli_chat_dirs(self):
		"""The override, else ~/.gemini/tmp when it exists, else nothing."""
		self.assertEqual(G._cli_chat_dirs(), [])
		os.makedirs(os.path.join(HOME, ".gemini", "tmp"))
		self.assertEqual(G._cli_chat_dirs(), [os.path.join(HOME, ".gemini", "tmp")])
		os.environ["GEMINI_CLI_TRANSCRIPTS_DIR"] = "/c/chats"
		self.assertEqual(G._cli_chat_dirs(), ["/c/chats"])

	def test_subagent_ids(self):
		"""Conversation ids are found in raw and in JSON-escaped form, once each; short ids and unreadable files are skipped."""
		p = write(os.path.join(TMP, "t.jsonl"), 'x {"conversationId": "abcdef12-0000"} y \\"conversationId\\": \\"abcdef12-0000\\" '
			'"conversationId":"12345678-aaaa" "conversationId": "short"')
		self.assertEqual(G._subagent_ids(p), ["abcdef12-0000", "12345678-aaaa"])
		self.assertEqual(G._subagent_ids(os.path.join(TMP, "none.jsonl")), [])

	def test_discover_antigravity_with_subagents(self):
		"""A conversation mentioning the project is a session; the subagent it launched is folded into it and not listed on its own."""
		proj = os.path.join(TMP, "myproject")
		root = os.path.join(TMP, "brain")
		os.environ["ANTIGRAVITY_BRAIN_DIR"] = root
		child = "bbbbbbbb-1111-2222"
		parent = self.brain(root, "aaaaaaaa-1111", "work in %s\n" % proj + json.dumps({"conversationId": child}) + json.dumps({"conversationId": "aaaaaaaa-1111"}) + json.dumps({"conversationId": "cccccccc-9999"}))
		self.brain(root, child, "child of %s\n" % proj)
		self.brain(root, "dddddddd-5555", "another project\n")
		found = G.discover(proj)
		self.assertEqual([s["sid"] for s in found], ["aaaaaaaa-1111"])
		s = found[0]
		self.assertEqual(s["provider"], "gemini")
		self.assertEqual(s["main_path"], parent)
		self.assertEqual([lbl for _, lbl in s["files"]], ["session", "agent:bbbbbbbb"])

	def test_discover_cli_chats(self):
		"""Chat files are taken when their folder is the project's path hash or their text names the project."""
		proj = os.path.join(TMP, "proj2")
		h = hashlib.sha256(os.path.abspath(proj).encode("utf-8")).hexdigest()
		os.environ["GEMINI_CLI_TRANSCRIPTS_DIR"] = os.path.join(TMP, "chats")
		a = write(os.path.join(TMP, "chats", h, "chats", "session-1.json"), "{}")
		b = write(os.path.join(TMP, "chats", "other", "chats", "session-2.json"), '{"cwd": "%s"}' % proj)
		write(os.path.join(TMP, "chats", "other", "chats", "session-3.json"), '{"cwd": "/elsewhere"}')
		write(os.path.join(TMP, "chats", "other", "chats", "notes.json"), "{}")
		found = {s["sid"]: s for s in G.discover(proj)}
		self.assertEqual(sorted(found), ["session-1", "session-2"])
		self.assertEqual(found["session-1"]["main_path"], a)
		self.assertEqual(found["session-2"]["files"], [(b, "session")])

	def test_discover_nothing(self):
		"""No Gemini folders give an empty list."""
		self.assertEqual(G.discover(os.path.join(TMP, "p")), [])


class Protocol(Env):
	"""Hook payload recognition and normalisation."""

	def test_detect_protocol(self):
		"""Antigravity keys and the Gemini CLI event names are recognised; anything else gives None."""
		for k in ("toolCall", "hookEventName", "conversationId", "workspacePaths"):
			self.assertEqual(G.detect_protocol({k: 1}), "antigravity")
		self.assertEqual(G.detect_protocol({"hook_event_name": "BeforeTool"}), "gemini-cli")
		self.assertEqual(G.detect_protocol({"hook_event_name": "PreCompress"}), "gemini-cli")
		self.assertIsNone(G.detect_protocol({"hook_event_name": "PreToolUse"}))
		self.assertIsNone(G.detect_protocol({}))

	def test_normalize_other_protocol(self):
		"""Gemini CLI payloads are left to the shared path."""
		self.assertIsNone(G.normalize("gemini-cli", {}, {}))

	def test_normalize_run_command(self):
		"""run_command becomes Bash with command taken from CommandLine; an existing command is kept."""
		d = {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls -l"}}}
		n = G.normalize("antigravity", d, {})
		self.assertEqual((n["tool_name"], n["raw_tool_name"], n["tool_input"]["command"]), ("Bash", "run_command", "ls -l"))
		d = {"toolCall": {"name": "run_command", "args": {"command": "keep", "CommandLine": "no"}}}
		self.assertEqual(G.normalize("antigravity", d, {})["tool_input"]["command"], "keep")
		d = {"toolCall": {"name": "run_command", "args": {}}}
		self.assertEqual(G.normalize("antigravity", d, {})["tool_input"]["command"], "")

	def test_normalize_file_and_subagent_tools(self):
		"""File tools get file_path from Path; invoke_subagent gets subagent_type, prompt and description."""
		for name, canon in (("edit_file", "Edit"), ("write_file", "Write"), ("read_file", "Read")):
			n = G.normalize("antigravity", {"toolCall": {"name": name, "args": {"Path": "/a/b"}}}, {})
			self.assertEqual((n["tool_name"], n["tool_input"]["file_path"]), (canon, "/a/b"))
		n = G.normalize("antigravity", {"toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research", "Prompt": "p", "Role": "r"}}}, {})
		self.assertEqual(n["tool_name"], "Agent")
		self.assertEqual((n["tool_input"]["subagent_type"], n["tool_input"]["prompt"], n["tool_input"]["description"]), ("research", "p", "r"))

	def test_normalize_fallbacks(self):
		"""A toolCall that is not an object falls back to tool_name / tool_input; no tool name leaves the tool keys out."""
		n = G.normalize("antigravity", {"toolCall": "x", "tool_name": "web_fetch", "tool_input": {"url": "u"}}, {})
		self.assertEqual((n["tool_name"], n["tool_input"]), ("WebFetch", {"url": "u"}))
		n = G.normalize("antigravity", {"toolCall": {"args": "bad"}}, {})
		self.assertNotIn("tool_name", n)
		n = G.normalize("antigravity", {}, {"tool_name": "Keep"})
		self.assertEqual(n, {"tool_name": "Keep"})

	def test_normalize_session_fields(self):
		"""Transcript path, conversation id, last input, continuation flag and event name are copied without overriding set keys."""
		d = {"transcriptPath": "/t", "conversationId": "c1", "lastUserInput": "hi", "continuationActive": 0, "hookEventName": "PreInvocation"}
		_, n = Q.P.normalize_hook_payload(d)
		self.assertEqual((n["transcript_path"], n["session_id"], n["prompt"], n["stop_hook_active"], n["hook_event_name"]),
			("/t", "c1", "hi", False, "PreInvocation"))
		_, n = Q.P.normalize_hook_payload(dict(d, continuationActive=1, session_id="mine", prompt="p"))
		self.assertEqual((n["session_id"], n["prompt"], n["stop_hook_active"]), ("mine", "p", True))

	def test_emit_pre_tool(self):
		"""Antigravity answers deny, or the default decision (unknown words become allow) with an optional reason; Gemini CLI allow or deny."""
		def pre(*a, **k):
			"""Return the parsed answer of emit_pre_tool."""
			rc, out = say(G.emit_pre_tool, *a, **k)
			self.assertEqual(rc, 0)
			return json.loads(out)
		self.assertEqual(pre("antigravity", denied_reason="no"), {"decision": "deny", "reason": "no"})
		self.assertEqual(pre("antigravity"), {"decision": "allow"})
		self.assertEqual(pre("antigravity", default_decision="force_ask", allow_reason="why"), {"decision": "force_ask", "reason": "why"})
		self.assertEqual(pre("antigravity", default_decision="bogus"), {"decision": "allow"})
		self.assertEqual(pre("gemini-cli", denied_reason="no"), {"decision": "deny", "reason": "no"})
		self.assertEqual(pre("gemini-cli", default_decision="ask", allow_reason="x"), {"decision": "allow"})

	def test_emit_post_tool_noop(self):
		"""Antigravity gets {}, Gemini CLI nothing."""
		self.assertEqual(say(G.emit_post_tool_noop, "antigravity"), (0, "{}\n"))
		self.assertEqual(say(G.emit_post_tool_noop, "gemini-cli"), (0, ""))

	def test_emit_context_and_stop(self):
		"""Antigravity formats; empty text gives {}; Gemini CLI uses the shared format (nothing for empty text)."""
		rc, out = say(G.emit_context, "antigravity", "PostToolUse", "hello")
		self.assertEqual(json.loads(out), {"injectSteps": [{"systemMessage": {"systemMessage": "hello"}}]})
		self.assertEqual(say(G.emit_context, "antigravity", "PostToolUse", ""), (0, "{}\n"))
		rc, out = say(G.emit_context, "gemini-cli", "PostToolUse", "hello")
		self.assertEqual(json.loads(out)["hookSpecificOutput"]["additionalContext"], "hello")
		self.assertEqual(say(G.emit_context, "gemini-cli", "PostToolUse", ""), (0, ""))
		rc, out = say(G.emit_stop, "antigravity", "stop it")
		self.assertEqual(json.loads(out), {"decision": "continue", "reason": "stop it"})
		self.assertEqual(say(G.emit_stop, "antigravity", ""), (0, "{}\n"))
		rc, out = say(G.emit_stop, "gemini-cli", "stop it", block=True)
		self.assertEqual(json.loads(out)["decision"], "block")
		self.assertEqual(say(G.emit_stop, "gemini-cli", ""), (0, ""))

	def test_odd_hook_input_never_raises(self):
		"""A `tool_input` that is no object counts as empty; an `invocationNum` that is no number does not raise."""
		for odd in ("abc", [1], 7):
			n = G.normalize("antigravity", {"tool_name": "run_command", "tool_input": odd}, {})
			self.assertEqual(n["tool_name"], "Bash")
			self.assertIsInstance(n["tool_input"], dict)
		self.assertIsInstance(G.repeat_invocation("antigravity", {"invocationNum": "x"}), bool)
		self.assertFalse(G.repeat_invocation("antigravity", {"invocationNum": "0"}))

	def test_repeat_invocation_and_shell_default(self):
		"""Only an Antigravity invocation number above 0 repeats; a bad or missing number counts as the first; shell default is Antigravity run_command only."""
		self.assertTrue(G.repeat_invocation("antigravity", {"invocationNum": 2}))
		self.assertFalse(G.repeat_invocation("antigravity", {"invocationNum": 0}))
		self.assertFalse(G.repeat_invocation("antigravity", {}))
		self.assertFalse(G.repeat_invocation("antigravity", {"invocationNum": None}))
		self.assertFalse(G.repeat_invocation("gemini-cli", {"invocationNum": 3}))
		cfg = {"antigravity_shell_default": "ask"}
		self.assertEqual(G.shell_default("antigravity", {"raw_tool_name": "run_command"}, cfg), "ask")
		self.assertIsNone(G.shell_default("antigravity", {"raw_tool_name": "read_file"}, cfg))
		self.assertIsNone(G.shell_default("gemini-cli", {"raw_tool_name": "run_command"}, cfg))
		self.assertIsNone(G.shell_default("antigravity", {"raw_tool_name": "run_command"}, {}))


class Nudges(Env):
	"""queue_nudge / pop_nudges."""

	def file(self):
		"""The nudge file content."""
		with open(os.path.join(STATE, "pending-nudges.json"), encoding="utf-8") as f:
			return json.load(f)

	def test_queue_and_pop(self):
		"""Queued messages come back once, in order; duplicates are not queued twice; nothing for another session."""
		G.queue_nudge(STATE, "s1", "first", now=NOW)
		G.queue_nudge(STATE, "s1", "second", now=NOW)
		G.queue_nudge(STATE, "s1", "first", now=NOW)
		self.assertEqual(G.pop_nudges(STATE, "other", now=NOW), [])
		self.assertEqual(G.pop_nudges(STATE, "s1", now=NOW), ["first", "second"])
		self.assertEqual(G.pop_nudges(STATE, "s1", now=NOW), [])

	def test_empty_arguments(self):
		"""No state folder or no message queues nothing; popping without a state folder gives an empty list; no session id uses `default`."""
		G.queue_nudge("", "s", "m")
		G.queue_nudge(STATE, "s", "")
		self.assertFalse(os.path.exists(STATE))
		self.assertEqual(G.pop_nudges("", "s"), [])
		G.queue_nudge(STATE, None, "m", now=NOW)
		self.assertEqual(list(self.file()), ["default"])
		self.assertEqual(G.pop_nudges(STATE, "", now=NOW), ["m"])

	def test_limit_per_session_and_sessions(self):
		"""Only the newest 5 messages per session and the newest 25 sessions are kept."""
		for i in range(8):
			G.queue_nudge(STATE, "s", "m%d" % i, now=NOW)
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), ["m3", "m4", "m5", "m6", "m7"])
		for i in range(30):
			G.queue_nudge(STATE, "sid%d" % i, "m", now=NOW)
		keys = list(self.file())
		self.assertEqual(len(keys), 25)
		self.assertNotIn("sid0", keys)
		self.assertIn("sid29", keys)
		G.queue_nudge(STATE, "s", "a", max_per_session=1, now=NOW)
		G.queue_nudge(STATE, "s", "b", max_per_session=1, now=NOW)
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), ["b"])

	def test_expiry(self):
		"""Entries older than the TTL are dropped on queue and on pop; plain old strings are kept; a short TTL is honoured."""
		G.queue_nudge(STATE, "s", "old", now=NOW - 10000)
		G.queue_nudge(STATE, "s", "new", now=NOW)
		self.assertEqual([x["msg"] for x in self.file()["s"]], ["new"])
		self.assertEqual(G.pop_nudges(STATE, "s", ttl=5, now=NOW + 60), [])
		write(os.path.join(STATE, "pending-nudges.json"), json.dumps({"s": ["plain", {"ts": NOW - 99999, "msg": "stale"}, {"msg": "no ts"}, {"ts": NOW, "msg": ""}, None]}))
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), ["plain"])

	def test_damaged_file(self):
		"""A damaged or non-object file is replaced on queue and reads as empty on pop; a non-list entry is reset."""
		write(os.path.join(STATE, "pending-nudges.json"), "{torn")
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), [])
		G.queue_nudge(STATE, "s", "m", now=NOW)
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), ["m"])
		write(os.path.join(STATE, "pending-nudges.json"), "[1]")
		G.queue_nudge(STATE, "s", "m2", now=NOW)
		self.assertEqual(list(self.file()), ["s"])
		write(os.path.join(STATE, "pending-nudges.json"), json.dumps({"s": "text"}))
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), [])
		write(os.path.join(STATE, "pending-nudges.json"), json.dumps({"s": "text"}))
		G.queue_nudge(STATE, "s", "fresh", now=NOW)
		self.assertEqual(G.pop_nudges(STATE, "s", now=NOW), ["fresh"])

	def test_unwritable_state_is_silent(self):
		"""A state folder that cannot be created does not raise."""
		blocker = write(os.path.join(TMP, "blocker2"), "file")
		G.queue_nudge(os.path.join(blocker, "sub"), "s", "m")


class Transcripts(Env):
	"""Transcript formats."""

	def test_sniff(self):
		"""`.json` files are Gemini CLI documents; Antigravity records are recognised by step_index or type."""
		self.assertEqual(G.sniff_path("/a/session-1.json"), "gemini-cli")
		self.assertIsNone(G.sniff_path("/a/transcript.jsonl"))
		self.assertEqual(G.sniff_record({"step_index": 3}), "antigravity")
		for t in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC"):
			self.assertEqual(G.sniff_record({"type": t}), "antigravity")
		self.assertIsNone(G.sniff_record({"type": "assistant"}))

	def test_doc_messages(self):
		"""Messages come newest first; a damaged file, a non-object or missing messages give []."""
		p = write(os.path.join(TMP, "s.json"), json.dumps({"messages": [{"n": 1}, {"n": 2}]}))
		self.assertEqual(G.doc_messages(p), [{"n": 2}, {"n": 1}])
		self.assertEqual(G.doc_messages(write(os.path.join(TMP, "b.json"), "{torn")), [])
		self.assertEqual(G.doc_messages(write(os.path.join(TMP, "l.json"), "[1]")), [])
		self.assertEqual(G.doc_messages(write(os.path.join(TMP, "n.json"), '{"messages": null}')), [])
		self.assertEqual(G.doc_messages(os.path.join(TMP, "missing.json")), [])
		self.assertIsNone(G._read_doc(os.path.join(TMP, "missing.json")))

	def test_record_fields_gemini_cli(self):
		"""Context, model, time and text of Gemini CLI messages; cached counts are included in the context."""
		m = {"type": "gemini", "content": "hi", "model": "gemini-2.5-pro", "timestamp": "2026-12-01T10:00:00Z", "tokens": {"input": 1000, "cached": 400}}
		self.assertEqual(G.ctx_from_record("gemini-cli", m, False), (1000,))
		self.assertEqual(G.ctx_from_record("gemini-cli", {"tokens": {"input": 10, "cached": 50}}, False), (60,))
		self.assertIsNone(G.ctx_from_record("gemini-cli", {"tokens": {}}, False))
		self.assertIsNone(G.ctx_from_record("gemini-cli", {}, False))
		self.assertEqual(G.model_from_record("gemini-cli", m, False), ("gemini-2.5-pro",))
		self.assertIsNone(G.model_from_record("gemini-cli", {"model": ""}, False))
		self.assertIsNone(G.model_from_record("gemini-cli", "text", False))
		self.assertIsNone(G.model_from_record("antigravity", m, False))
		self.assertEqual(G.ts_from_record("gemini-cli", m, False), (Q.P._iso_to_epoch("2026-12-01T10:00:00Z"),))
		self.assertIsNone(G.ts_from_record("gemini-cli", {"tokens": {"input": 1}}, False))
		self.assertIsNone(G.ts_from_record("gemini-cli", {"timestamp": "2026-12-01T10:00:00Z"}, False))
		self.assertEqual(G.text_from_record("gemini-cli", m), ("hi",))
		self.assertEqual(G.text_from_record("gemini-cli", {"type": "assistant", "content": 5}), ("5",))
		self.assertIsNone(G.text_from_record("gemini-cli", {"type": "user", "content": "x"}))
		self.assertIsNone(G.text_from_record("gemini-cli", {"type": "gemini", "content": ""}))

	def test_record_fields_antigravity(self):
		"""Context, time and text of PLANNER_RESPONSE records; other records give None."""
		r = {"type": "PLANNER_RESPONSE", "input_tokens": 7, "cache_read_tokens": 3, "created_at": "2026-12-01T10:00:00Z", "content": "ok"}
		self.assertEqual(G.ctx_from_record("antigravity", r, False), (10,))
		self.assertEqual(G.ctx_from_record("antigravity", {"type": "PLANNER_RESPONSE", "input_tokens": None, "cache_read_tokens": 4}, False), (4,))
		self.assertIsNone(G.ctx_from_record("antigravity", {"type": "PLANNER_RESPONSE"}, False))
		self.assertIsNone(G.ctx_from_record("antigravity", {"type": "GENERIC", "input_tokens": 9}, False))
		self.assertEqual(G.ts_from_record("antigravity", r, False), (Q.P._iso_to_epoch("2026-12-01T10:00:00Z"),))
		self.assertEqual(G.ts_from_record("antigravity", dict(r, created_at=None, timestamp="2026-12-02T10:00:00Z"), False),
			(Q.P._iso_to_epoch("2026-12-02T10:00:00Z"),))
		self.assertIsNone(G.ts_from_record("antigravity", {"type": "GENERIC"}, False))
		self.assertEqual(G.text_from_record("antigravity", r), ("ok",))
		self.assertIsNone(G.text_from_record("antigravity", {"type": "PLANNER_RESPONSE", "content": ""}))
		self.assertIsNone(G.text_from_record("antigravity", {"type": "GENERIC", "content": "x"}))

	def test_transcript_agent_id(self):
		"""Only a file named transcript.* gives the folder name."""
		self.assertEqual(G.transcript_agent_id(os.path.join("x", "abc123", "transcript.jsonl")), "abc123")
		self.assertEqual(G.transcript_agent_id(os.path.join("x", "abc123", "other.jsonl")), "")

	def test_main_transcript_agent_id(self):
		"""Canonical Antigravity brain transcripts carry no sub-agent id."""
		logs = os.path.join(HOME, ".gemini", "antigravity", "brain", "abc123", ".system_generated", "logs")
		self.assertEqual(G.transcript_agent_id(os.path.join(logs, "transcript.jsonl")), "")
		self.assertEqual(G.transcript_agent_id(os.path.join(logs, "transcript_full.jsonl")), "")
		self.assertEqual(G.transcript_agent_id(os.path.join(logs, "def456", "transcript.jsonl")), "def456")

	def test_parse_events_dispatch(self):
		"""The format picks the parser; an unknown format gives []."""
		self.assertEqual(G.parse_events("other", "/nowhere"), [])
		self.assertEqual(G.parse_events("antigravity", "/nowhere"), [])
		self.assertEqual(G.parse_events("gemini-cli", "/nowhere"), [])

	def test_unquote_and_clean_args(self):
		"""Quoted string values lose their quotes (JSON escapes are decoded, bad JSON is cut); other values stay; non-dicts give {}."""
		self.assertEqual(G._unquote_arg('"a\\nb"'), "a\nb")
		self.assertEqual(G._unquote_arg('"bad \\q"'), "bad \\q")
		self.assertEqual(G._unquote_arg('"'), '"')
		self.assertEqual(G._unquote_arg("plain"), "plain")
		self.assertEqual(G._unquote_arg(5), 5)
		self.assertEqual(G._clean_agy_args({"a": '"x"', "b": 2}), {"a": "x", "b": 2})
		self.assertEqual(G._clean_agy_args(None), {})
		self.assertEqual(G._clean_agy_args(["x"]), {})

	def test_parse_antigravity(self):
		"""Requests carry tokens and tool calls; GENERIC steps pair with calls in order; damaged and foreign lines are skipped."""
		lines = [
			json.dumps({"type": "PLANNER_RESPONSE", "created_at": "t1", "model": "m", "input_tokens": 5, "cache_read_tokens": 2, "output_tokens": 9,
				"tool_calls": [
					{"name": "run_command", "args": {"CommandLine": '"ls"'}},
					{"name": "edit_file", "args": {"Path": "/p"}},
					{"name": "invoke_subagent", "args": {"Prompt": "do", "Role": "r"}},
					"not a call",
					{"args": "bad"}]}),
			"{torn",
			"[1]",
			json.dumps({"type": "GENERIC", "timestamp": "t2", "content": "result text"}),
			json.dumps({"type": "GENERIC", "timestamp": "t3", "content": {"a": 1}}),
			json.dumps({"type": "GENERIC", "timestamp": "t4", "content": ""}),
			json.dumps({"type": "GENERIC", "timestamp": "t5", "content": "no call left"}),
			json.dumps({"type": "PLANNER_RESPONSE", "timestamp": "t6", "tool_calls": None}),
		]
		p = write(os.path.join(TMP, "a", "transcript.jsonl"), "\n".join(lines) + "\n")
		ev = G.parse_events("antigravity", p)
		self.assertEqual([e["kind"] for e in ev], ["request", "tool_result", "tool_result", "tool_result", "tool_result", "request"])
		req = ev[0]
		self.assertEqual((req["ts"], req["model"], req["input"], req["cache_read"], req["output"]), ("t1", "m", 5, 2, 9))
		self.assertEqual([c[0] for c in req["tool_uses"]], ["Bash", "Edit", "Agent", ""])
		self.assertEqual(req["tool_uses"][0][1]["command"], "ls")
		self.assertEqual(req["tool_uses"][1][1]["file_path"], "/p")
		self.assertEqual(req["tool_uses"][2][1]["prompt"], "do")
		self.assertEqual((ev[1]["tool"], ev[1]["chars"], ev[1]["t_use"], ev[1]["ts"]), ("Bash", len("result text"), "t1", "t2"))
		self.assertEqual(ev[2]["chars"], len(json.dumps({"a": 1})))
		self.assertEqual((ev[3]["chars"], ev[3]["tool"]), (0, "Agent"))
		self.assertEqual(ev[4]["chars"], len("no call left"))
		self.assertEqual(ev[5]["model"], "")

	def test_parse_antigravity_unreadable(self):
		"""A missing path gives []."""
		self.assertEqual(G._parse_antigravity(os.path.join(TMP, "nothing.jsonl")), [])

	def test_parse_gemini_cli(self):
		"""A request reports uncached input and output with thoughts, followed by its tool results."""
		doc_ = {"messages": [
			{"type": "user", "content": "q"},
			"junk",
			{"type": "gemini", "timestamp": "t1", "model": "gm", "tokens": {"input": 100, "cached": 30, "output": 10, "thoughts": 5},
				"toolCalls": [
					{"name": "run_shell_command", "args": {"command": "ls"}, "result": "abc"},
					{"name": "read_file", "args": "bad", "result": {"k": 1}},
					"junk",
					{"name": "web_fetch"}]},
			{"type": "assistant", "timestamp": "t2"},
		]}
		p = write(os.path.join(TMP, "g", "session-1.json"), json.dumps(doc_))
		ev = G.parse_events("gemini-cli", p)
		self.assertEqual([e["kind"] for e in ev], ["request", "tool_result", "tool_result", "tool_result", "request"])
		self.assertEqual((ev[1]["tool"], ev[1]["chars"], ev[1]["args"]), ("Bash", 3, {"command": "ls"}))
		self.assertEqual((ev[2]["tool"], ev[2]["args"], ev[2]["chars"]), ("Read", {}, len(json.dumps({"k": 1}))))
		self.assertEqual((ev[3]["tool"], ev[3]["chars"]), ("WebFetch", 0))
		req = ev[0]
		self.assertEqual((req["model"], req["input"], req["cache_read"], req["output"]), ("gm", 70, 30, 15))
		self.assertEqual(len(req["tool_uses"]), 3)
		self.assertEqual((ev[4]["input"], ev[4]["output"], ev[4]["tool_uses"]), (0, 0, []))

	def test_parse_gemini_cli_unreadable(self):
		"""Damaged, missing and message-less documents give []."""
		self.assertEqual(G.parse_events("gemini-cli", write(os.path.join(TMP, "g", "bad.json"), "{torn")), [])
		self.assertEqual(G.parse_events("gemini-cli", write(os.path.join(TMP, "g", "none.json"), '{"messages": null}')), [])


if __name__ == "__main__":
	unittest.main(verbosity=1)
