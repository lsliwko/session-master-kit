#!/usr/bin/env python3
"""The review role limit, the bounds of a joint review, the cache lifetime without a choice, a review that overran and faults.md."""
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"
sys.dont_write_bytecode = True
sys.path.insert(0, str(KIT))
import master  # noqa: E402,F401  (sets up the kit's modules)

from smk.base.errors import KitError  # noqa: E402
from smk.session import home  # noqa: E402

P = home.P
SESSION = "12ab3456-1234-4567-89ab-0123456789ab"


class Temp(unittest.TestCase):
	"""A temporary project and state, no limit in the environment."""

	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = Path(tmp.name).resolve()
		self.state = self.root / "state"
		self.state.mkdir()
		env = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex"), "HOME": str(self.root / "user")})
		env.start()
		self.addCleanup(env.stop)
		for key in ("MAIN_CONTEXT_HARD", "CONTEXT_CAP_TOKENS", "SMK_REVIEW_FAULTS"):
			os.environ.pop(key, None)

	def patch(self, target, name, value):
		patcher = mock.patch.object(target, name, value, create=True)
		patcher.start()
		self.addCleanup(patcher.stop)


class RoleLimit(Temp):
	"""The `review` role beside master, agent and research."""

	def context(self, config=None):
		module = tkit.load("agent_context", folder=KIT)
		module.M = types.SimpleNamespace(P=P, CONFIG=config or {}, STATE=str(self.state))
		return module

	def test_every_provider_has_max_as_the_default(self):
		self.assertIn("review", P.ROLES)
		for owner in P.iter_providers():
			model = next(iter(owner.MODEL_WINDOWS), None)
			with self.subTest(owner.NAME):
				got = P.role_limit(owner.NAME, "review", {}, {}, model=model)
				self.assertTrue(got["source"].startswith("max"), got)
				if got["window"]:
					self.assertGreaterEqual(got["tokens"], got["window"] - P.HOST_MARGIN)

	def test_a_saved_number_wins_over_the_default_and_the_config(self):
		settings = {"provider_rules": {"claude": {"review_context": 180000}}}
		config = {"context_cap": {"review": 190000}}
		self.assertEqual(P.role_limit("claude", "review", config, settings, model="opus")["tokens"], 180000)
		self.assertEqual(P.role_limit("claude", "review", config, {}, model="opus")["tokens"], 190000)
		self.assertEqual(self.context(config).review_limit("claude", "opus", None)["tokens"], 190000)

	def test_context_limit_wins_with_a_reason(self):
		context = self.context()
		got = context.review_limit("claude", "opus", 160000, why="a small follow-up review of two lines")
		self.assertEqual(got["tokens"], 160000)
		with self.assertRaises(KitError):
			context.review_limit("claude", "opus", 160000)

	def test_the_dashboard_keeps_the_key(self):
		module = P  # the rule keys are checked where the dashboard saves them
		self.assertIsNotNone(module)
		from smk.dashboard import provider_limits
		self.assertEqual(provider_limits._context_rule({"review_context": "max"}), {"review_context": "max"})


class LaunchRules(Temp):
	"""The smaller-window reason holds at every start, also for a queued or written limit."""

	def context(self):
		module = tkit.load("agent_context", folder=KIT)
		module.M = types.SimpleNamespace(P=P, CONFIG={}, STATE=str(self.state))
		return module

	def test_max_asks_for_no_smaller_window(self):
		context = self.context()
		full = context.review_limit("gpt", "gpt-6.3-astra", None)
		parsed = P.parse_context_limit("max", "gpt", "gpt-6.3-astra", {}, {})
		self.assertEqual(context.review_limit("gpt", "gpt-6.3-astra", parsed)["tokens"], full["tokens"])

	def test_a_smaller_limit_written_in_a_brief_needs_the_reason(self):
		context = self.context()
		held = {"tokens": 200000, "reason": "manual override"}
		with self.assertRaises(KitError):
			context.review_limit("claude", "opus", None, held)
		why = "a small diff of one short file"
		self.assertEqual(context.review_limit("claude", "opus", None, held, why)["tokens"], 200000)
		kept = {"tokens": 200000, "reason": "manual override, smaller review window: " + why}
		self.assertEqual(context.review_limit("claude", "opus", None, kept), kept)

	def test_the_queue_passes_the_reason_on(self):
		from smk.jobqueue import agent_job
		_, options = agent_job._options(["j", "b", "--context-reason", "a small diff of one short file"], agent_job._VALUES)
		self.assertIn("context-reason", options)
		self.assertIn("context-reason", agent_job._LAUNCHER)



class TickedProvider(Temp):
	"""The "Use for reviews" ticks move a review brief and no other one."""

	def setUp(self):
		super().setUp()
		from smk.agents import briefs
		self.briefs = briefs
		self.patch(briefs, "_brief_provider", lambda provider, tasks: provider or "claude")
		self.patch(briefs.processes, "session_provider", lambda: "claude")
		self.patch(home, "STATE", str(self.state))
		self.patch(home, "CONFIG", {"reviews": {"prefer_codex": True}})
		self.patch(briefs.reviewers, "pick", lambda **k: "gpt")
		self.patch(briefs.reviewers, "enabled", lambda *a: ["claude", "gpt"])
		self.patch(briefs.reviewers, "_settings", lambda: {})
		self.patch(briefs.reviewers._home(), "CONFIG", {"reviews": {"prefer_codex": True}})	# an earlier test may have loaded its own `home`

	def test_a_review_brief_goes_to_a_ticked_provider(self):
		self.assertEqual(self.briefs._recommend_brief(None, None, [], "review")[0], "gpt")
		self.assertEqual(self.briefs._recommend_brief(None, None, [], "code,review")[0], "gpt")
		self.assertNotEqual(self.briefs._recommend_brief(None, None, [], "code")[0], "gpt")

	def test_a_task_bound_elsewhere_is_no_candidate(self):
		seen = {}
		self.patch(self.briefs._submod("ledger"), "task_provider_check", lambda task, name: (name == "claude", "bound to claude"))
		self.patch(self.briefs.reviewers, "pick", lambda usable, **k: seen.update({n: usable(n) for n in ("claude", "gpt")}) or "claude")
		self.patch(home, "CONFIG", {"reviews": {"prefer_codex": True}})
		self.patch(self.briefs.reviewers, "check", lambda *a: None)
		self.briefs._recommend_brief(None, None, [1], "review")
		self.assertEqual(seen, {"claude": None, "gpt": "bound to claude"})

	def test_another_provider_or_model_is_refused(self):
		from smk.base.errors import KitError
		for provider, model in (("claude", None), (None, "claude-sonnet-5-6"), ("gpt", "claude-sonnet-5-6")):
			with self.assertRaisesRegex(KitError, "Use for reviews"):
				self.briefs._recommend_brief(provider, model, [], "review")


	def test_a_review_under_a_design_role_is_a_review(self):
		from smk.base.errors import KitError
		quota = self.briefs._submod("provider_quota")
		self.patch(quota, "cached_order", lambda *a, **k: (["claude", "gpt"], {}))
		self.patch(self.briefs.P, "saved_settings", lambda *a: {"provider_rules": {n: {"complexity": "very_high"} for n in ("claude", "gpt")}})
		self.assertEqual(self.briefs._recommend_brief(None, None, [], "design")[0], "claude")
		for kind in ("design,review", "master,review", "review,design"):
			with self.subTest(kind):
				self.assertEqual(self.briefs._recommend_brief(None, "top", [], kind)[0], "gpt")
				with self.assertRaisesRegex(KitError, "Use for reviews"):
					self.briefs._recommend_brief("claude", "top", [], kind)


class HourlyPrice(Temp):
	"""Rolling dashboard totals count the long-context rates."""

	def test_hourly_totals_hold_the_extra(self):
		from smk.dashboard import metrics_hourly, metrics_usage_rows, shared
		path = self.root / "rollout-x.jsonl"
		rows = [{"type": "turn_context", "payload": {"model": "gpt-6.3-astra"}},
		        {"timestamp": "2026-01-01T12:00:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": {
		            "last_token_usage": {"input_tokens": 272001, "cached_input_tokens": 200000, "output_tokens": 1000}}}}]
		path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
		session = {"sid": "s", "provider": "gpt", "files": [(str(path), "session")]}
		self.patch(shared, "M", types.SimpleNamespace(CONFIG={}, PROJECT=str(self.root), PROJECTS=None))
		self.patch(shared, "P", P)
		self.patch(P, "discover_sessions", lambda folder: [session])
		self.patch(metrics_usage_rows, "_load_usage_rows", lambda: None)
		series = {}
		data = metrics_hourly._collect_hourly_tokens_24h([], now=1767268800.0 + 600, usage_events=(), request_windows=series)
		spent = sum(row["24h"]["est_usd"] for found in series.values() for row in [found["_request_windows"]])
		self.assertAlmostEqual(spent, (72001 * 16 + 200000 * 0.8 + 1000 * 60) / 1e6, places=5)


class JointBounds(Temp):
	"""A joint review above 4 changes, 300 KB or 100 files is refused with a split."""

	def bounded(self, changes, kb=300, files=100, count=4):
		from smk.upkeep import batch, batch_review, batch_run
		values = {"review_max_kb": kb, "review_max_files": files, "review_group": count}
		part = [{"job": "j%d" % i} for i in range(changes)]
		sizes = lambda p, s, j: (len(p) * 100 * 1024, len(p) * 30)
		with mock.patch.object(batch, "setting", lambda name, key: values[name]), mock.patch.object(batch_review, "_size", sizes):
			batch_review._bounded("1", {"project": "home"}, [part], "a", "b")

	def test_defaults(self):
		from smk.project import settings
		got = [settings.DEFAULTS["batch.review_" + n][0] for n in ("group", "max_kb", "max_files")] if hasattr(settings, "DEFAULTS") else None
		if got is None:
			text = (KIT / "smk" / "project" / "settings.py").read_text(encoding="utf-8")
			got = [4, 300, 100] if all('"batch.review_%s": (%d,' % (n, v) in text for n, v in (("group", 4), ("max_kb", 300), ("max_files", 100))) else None
		self.assertEqual(got, [4, 300, 100])

	def test_each_limit_refuses_with_a_split(self):
		for name, changes, limits in (("kb", 3, dict(kb=250, files=1000)), ("files", 3, dict(kb=10000, files=70)),
		                              ("changes", 3, dict(kb=10000, files=1000, count=2))):
			with self.subTest(name):
				with self.assertRaisesRegex(KitError, "--split"):
					self.bounded(changes, **limits)

	def test_inside_the_limits(self):
		self.bounded(3, kb=300, files=100, count=4)


class CacheDefault(Temp):
	"""Without a choice the lifetime is 1 hour; a saved or held value stays."""

	def setUp(self):
		super().setUp()
		(self.root / ".claude").mkdir()
		self.path = self.root / ".claude" / "settings.local.json"
		from smk.usage import cache_ttl, context_tuning
		self.ttl, self.compact = cache_ttl, context_tuning.compact_config

	def apply_default(self, config=None):
		return self.ttl.apply_default(P, str(self.state), config or {}, str(self.root), self.compact)

	def held(self):
		return json.loads(self.path.read_text(encoding="utf-8"))

	def test_no_choice_gets_one_hour(self):
		self.apply_default()
		self.assertEqual(self.held(), {"promptCacheTtl": "1h", "subagentPromptCacheTtl": "1h"})

	def test_a_held_value_stays(self):
		self.path.write_text('{"promptCacheTtl": "5m"}', encoding="utf-8")
		self.apply_default()
		self.assertEqual(self.held()["promptCacheTtl"], "5m")
		self.assertEqual(self.held()["subagentPromptCacheTtl"], "1h")

	def test_a_saved_choice_wins(self):
		(self.state / "general-settings.json").write_text(json.dumps({"provider_rules": {"claude": {"master_cache_ttl": "5m"}}}), encoding="utf-8")
		self.apply_default()
		self.assertEqual(self.held()["promptCacheTtl"], "5m")

	def test_a_choice_taken_back_writes_one_hour(self):
		self.ttl.apply(P, str(self.state), {}, str(self.root), "claude", {"master": "5m"}, self.compact)
		self.ttl.apply(P, str(self.state), {}, str(self.root), "claude", {"master": None}, self.compact)
		self.assertEqual(self.held()["promptCacheTtl"], "1h")

	def test_no_host_folder_no_file(self):
		(self.root / ".claude").rmdir()
		self.assertEqual(self.apply_default(), [])
		self.assertFalse((self.root / ".claude").exists())


class Overrun(Temp):
	"""The provider's session log decides; unknown is never clean."""

	def rollout(self, *rows):
		folder = self.root / "codex" / "sessions" / "2026" / "01" / "01"
		folder.mkdir(parents=True, exist_ok=True)
		meta = {"type": "session_meta", "payload": {"cwd": str(self.root), "id": SESSION}}
		(folder / ("rollout-2026-01-01T00-00-00-%s.jsonl" % SESSION)).write_text(
			"".join(json.dumps(r) + "\n" for r in (meta,) + rows), encoding="utf-8")

	def tokens(self, total):
		return {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": total, "total_tokens": total},
		                                                                      "total_token_usage": {"input_tokens": total, "total_tokens": total}}}}

	def state_of(self, limit=300000, log=None, provider="gpt"):
		return P.get_provider(provider).review_overrun(str(self.root), SESSION, log, str(self.state / "compactions.jsonl"), limit)[0]

	def test_clean_compacted_limit_unknown(self):
		self.assertEqual(self.state_of(), "unknown")
		self.rollout(self.tokens(1000))
		self.assertEqual(self.state_of(), "clean")
		self.assertEqual(self.state_of(limit=900), "limit")
		self.rollout(self.tokens(1000), {"type": "compacted", "timestamp": "2026-01-01T00:00:01Z", "payload": {}})
		self.assertEqual(self.state_of(), "compacted")
		folder = self.root / "copilot-home" / "session-state" / SESSION
		folder.mkdir(parents=True)
		(folder / "events.jsonl").write_text('{"type":"session.start"}\n{"type":"session.compaction_start"}\n{"type":"session.compaction_complete","data":{"success":false}}\n')
		self.patch(P.get_provider("copilot"), "_worker_usage", lambda *_: {1: (0, 0, 0, "", "", 30, 0, 0, 0)})
		self.assertEqual(self.state_of(provider="copilot", log=self.root / "copilot.log"), "clean")

	def test_an_error_record_counts_and_read_text_does_not(self):
		log = self.root / "claude.log"
		log.write_text(json.dumps([{"type": "user", "text": "prompt is too long"}]) + "\n", encoding="utf-8")
		self.assertEqual(P.get_provider("claude").context_error(str(log)), "")
		log.write_text(json.dumps([{"type": "result", "is_error": True, "result": "Prompt is too long"}]) + "\n", encoding="utf-8")
		self.assertEqual(self.state_of(log=str(log), provider="claude"), "limit")

	def test_a_provider_without_a_session_log_is_unknown(self):
		self.assertEqual(self.state_of(provider="aider"), "unknown")


BRIEF = """JOB rev. Status file: docs/agent-status/rev.md
JOINT REVIEW: batch 3; changes: a b c d
CHANGE SIZES: {"a": [100, ["x.py"]], "b": [100, ["x.py"]], "c": [150, ["y.py"]], "d": [60, ["z.py"]]}
| Change | Tasks | Files | Test |
|---|---|---|---|
| a | T1 | x.py | - |
| b | T2 | x.py | - |
| c | T3 | y.py | - |
| d | T4 | z.py | - |
Give the counts `a=PLANTED/CAUGHT b=PLANTED/CAUGHT c=PLANTED/CAUGHT d=PLANTED/CAUGHT`.
"""


class Settle(Temp):
	"""A review that overran never passes and is queued again in two parts, once."""

	def setUp(self):
		super().setUp()
		from smk.agents import review_run
		self.r = review_run
		self.patch(review_run.home, "STATE", str(self.state))
		self.patch(review_run.home, "CONFIG", {})
		self.queued = []

	def settle(self, job="rev", brief=BRIEF, overrun=("compacted", "compacted 1 time(s)"), report="GATE: PASS\n", faults="no fault so far\n"):
		work = self.root / job
		work.mkdir(exist_ok=True)
		(work / "report.md").write_text(report, encoding="utf-8")
		(work / "faults.md").write_text(self.r.FAULTS_HEADER + faults, encoding="utf-8")
		return self.r.settle(job=job, run="run-" + job, brief=brief, work=work, tasks=[1], provider="gpt", model=None, overrun=overrun,
		                     status_path=None, queue=lambda name, path: self.queued.append((name, Path(path).read_text(encoding="utf-8"))))

	def test_clean_passes(self):
		self.assertEqual(self.settle(overrun=("clean", "")), "")
		self.assertEqual(self.r.refusal("3", ["a"]), "")

	def test_split_and_queued_once_without_a_pass(self):
		message = self.settle()
		self.assertIn("does not count", message)
		self.assertIn("faults.md", message)
		self.assertNotIn("GATE: PASS", (self.root / "rev" / "report.md").read_text(encoding="utf-8"))
		self.assertIn("overrun", self.r.refusal("3", ["a"]))
		self.assertEqual([name for name, _ in self.queued], ["rev-a", "rev-b"])
		changes = [self.r.MARKER.search(text)[2].split() for _, text in self.queued]
		self.assertEqual(sorted(changes[0] + changes[1]), ["a", "b", "c", "d"])
		self.assertTrue(any({"a", "b"} <= set(part) for part in changes), changes)
		for (name, text), part in zip(self.queued, changes):
			self.assertIn("docs/agent-status/%s.md" % name, text)
			for change in "abcd":
				self.assertEqual("| %s |" % change in text, change in part, (name, change))
				self.assertEqual("%s=PLANTED/CAUGHT" % change in text, change in part, (name, change))
		self.settle()
		self.assertEqual(len(self.queued), 2)

	def test_a_part_stays_until_the_queue_has_it(self):
		queued = []

		def queue(name, path):
			queued.append(name)
			return "no quota" if name == "rev-b" and queued.count(name) == 1 else ""

		def settle():
			return self.r.settle(job="rev", run="r", brief=BRIEF, work=self.root / "rev", tasks=[1], provider="gpt", model=None,
			                     overrun=("limit", "limit"), status_path=None, queue=queue)
		(self.root / "rev").mkdir()
		with mock.patch.object(self.r, "part_brief", side_effect=OSError(28, "no space")):
			with self.assertRaises(OSError):
				settle()
		self.assertIn("rev-b (", settle())	# neither part was queued before the disk was full
		self.assertEqual(queued, ["rev-a", "rev-b"])
		with mock.patch.object(self.r, "part_brief", side_effect=OSError(28, "no space")):
			with self.assertRaises(OSError):
				settle()
		settle()
		self.assertEqual(queued, ["rev-a", "rev-b", "rev-b"])
		self.assertIn("queued before", settle())
		self.assertEqual(len(queued), 3)

	def test_the_lock_of_another_batch_does_not_hold_the_parts_up(self):
		"""Each batch has its own lock: a settlement of batch 4 that goes on keeps nothing of batch 3 from the queue."""
		tried, real = [], self.r.PC.lock_ex

		def busy(stream, *wait):
			tried.append(os.path.basename(stream.name))
			return "4" not in tried[-1] and "repeat" not in tried[-1] and real(stream, *wait)
		with mock.patch.object(self.r.PC, "lock_ex", busy):
			self.settle()
			self.assertEqual([name for name, _ in self.queued], ["rev-a", "rev-b"])
			self.assertIn("Another settlement", self.settle(job="four", brief=BRIEF.replace("batch 3", "batch 4")))
		self.assertEqual(len({name for name in tried if name.startswith("batch-")}), 2, tried)

	def test_a_part_that_waits_is_sent_by_another_review_too(self):
		"""The same batch and changes, reviewed again by another job: the parts of the first one that the queue does not have go on."""
		queued = []

		def queue(name, path):
			queued.append(name)
			return "no quota" if queued == ["rev-a"] else ""

		def settle(job):
			(self.root / job).mkdir(exist_ok=True)
			return self.r.settle(job=job, run="r-" + job, brief=BRIEF, work=self.root / job, tasks=[1], provider="gpt", model=None,
			                     overrun=("limit", "limit"), status_path=None, queue=queue)
		settle("rev")
		message = settle("other")
		self.assertEqual(queued, ["rev-a", "rev-b", "rev-a"], message)
		self.assertIn("queued before", settle("other"))
		self.assertIn("queued before", settle("rev"))
		self.assertEqual(len(queued), 3)

	def test_a_review_without_a_report_proves_nothing(self):
		self.assertIn("no report", self.settle(overrun=("clean", ""), report=""))
		self.assertEqual(self.r.unproven("3", ["a"]), ["a"])

	def test_what_lets_a_single_review_start(self):
		self.patch(self.r.home, "PROJECTS", None)
		self.patch(self.r.home, "CONFIG", {"batch": {"review": True}})
		for line, starts in (("JOINT REVIEW: batch 3; changes: a", True), ("JOINT REVIEW: batch 3; changes:     ", False),
		                     ("PRE-RELEASE REVIEW: 1.2.3", True), ("PRE-RELEASE REVIEW: 1.2.3.", True), ("PRE-RELEASE REVIEW: 1.2.3invalid", False),
		                     ("PRE-RELEASE REVIEW: 1.2.3.4", False), ("SINGLE REVIEW: urgent repair", True), ("SINGLE REVIEW: .", False),
		                     ("SINGLE REVIEW: <reason>", False)):
			self.assertEqual(self.r.single_refusal("home", line + "\n") == "", starts, line)

	def test_clean_parts_supersede(self):
		self.settle()
		for name, text in list(self.queued):
			self.settle(job=name, brief=text, overrun=("clean", ""))
		self.assertEqual(self.r.refusal("3", ["a", "b", "c", "d"]), "")

	def test_brief_naming_the_order_file(self):
		order = self.state / "batch-3" / "review.md"
		order.parent.mkdir()
		order.write_text(BRIEF, encoding="utf-8")
		self.settle(brief="JOB rev. Read %s and review.\n" % order)
		self.assertEqual(len(self.queued), 2)
		for name, text in self.queued:
			own = order.with_name("review-%s.md" % name)
			self.assertIn(str(own), text)
			self.assertLess(len(self.r.MARKER.search(own.read_text(encoding="utf-8"))[2].split()), 4)

	def test_single_change_goes_to_the_master(self):
		message = self.settle(brief='JOINT REVIEW: batch 3; changes: c\nCHANGE SIZES: {"c": [153600, []]}\n')
		self.assertIn("150 KB", message)
		self.assertIn("One change alone", message)
		self.assertEqual(self.queued, [])

	def test_switched_off(self):
		self.patch(self.r.home, "CONFIG", {"reviews": {"repeat_on_overrun": False}})
		self.assertIn("off", self.settle())
		self.assertEqual(self.queued, [])

	def test_unknown_is_no_pass(self):
		self.assertIn("unknown", self.settle(overrun=("unknown", "no log")))
		self.assertEqual(self.queued, [])
		self.assertIn("unknown", self.r.refusal("3", ["a"]))

	def test_faults_in_the_report_beside_an_empty_file(self):
		for report in ("GATE: FAIL\n", "a | fault | x.py:3 | wrong\n", "broken at smk/x.py:12\n"):
			with self.subTest(report):
				self.assertIn("faults.md missing", self.settle(overrun=("clean", ""), report=report, faults=""))
		self.assertEqual(self.settle(overrun=("clean", ""), report="GATE: PASS\n| Change | a | b |\n|---|---|---|\n", faults=""), "")


class Faults(Temp):
	"""faults.md: made by the launcher, reminded, named after a compaction."""

	def setUp(self):
		super().setUp()
		from smk.agents import review_run
		self.r = review_run
		self.path = self.r.prepare(self.root / "work", False)

	def test_header_and_fixed_line(self):
		self.assertEqual(self.r.entries(self.path), [])
		text = self.r.with_line("Do the review.\n")
		self.assertIn(self.r.BRIEF_LINE, text)
		self.assertEqual(self.r.with_line(text), text)

	def test_reminder_after_ten_minutes_and_at_half(self):
		self.assertIsNone(self.r.reminder(self.path, 10, 1000, now=0))
		self.assertIsNone(self.r.reminder(self.path, 100, 1000, now=599))
		self.assertIn("10 minutes", self.r.reminder(self.path, 100, 1000, now=600))
		self.assertIn("half", self.r.reminder(self.path, 500, 1000, now=700))
		self.assertIsNone(self.r.reminder(self.path, 600, 1000, now=710))
		with open(self.path, "a", encoding="utf-8") as f:
			f.write("no fault so far (a.py)\n")
		self.assertIsNone(self.r.reminder(self.path, 600, 1000, now=5000))

	def test_compaction_text(self):
		self.assertIsNone(self.r.compaction_text())
		os.environ["SMK_REVIEW_FAULTS"] = str(self.path)
		self.assertIn(str(self.path), self.r.compaction_text())


class Queued(Temp):
	"""The repeat is a queue row of kind review."""

	def test_row(self):
		from smk.jobqueue import agent_job, starts, store
		self.patch(home, "STATE", str(self.state))
		brief = self.root / "b.md"
		brief.write_text("x", encoding="utf-8")
		added = []
		self.patch(starts, "live_lock", lambda: {"fence_token": 7})
		self.patch(agent_job, "_ready", lambda: {})
		self.patch(agent_job, "_checked", lambda row, name, cfg: (0, ""))
		self.patch(agent_job, "_row", lambda kind, what, task, start, *a: {"start": start})
		self.patch(agent_job, "_hand_in", lambda row, files: added.append(row))
		self.assertEqual(agent_job.queue_repeat("rev-a", str(brief), [1], "gpt", "m", "home", str(self.root)), "")
		self.assertEqual(added[0]["start"]["options"], {"kind": "review", "model": "m"})
		self.patch(agent_job.reviewers, "reviewers", lambda explicit=False: ["claude", "copilot"] if explicit else ["claude"])
		self.assertEqual(agent_job.queue_repeat("rev-c", str(brief), [1], "gpt", "m", "home", str(self.root)), "")
		self.assertEqual(added[-1]["start"]["providers"], ["claude"])
		self.patch(starts, "live_lock", lambda: None)
		self.assertIn("master", agent_job.queue_repeat("rev-b", str(brief), [1], "gpt", None, "home", str(self.root)))
		self.assertIsNotNone(store)


if __name__ == "__main__":
	unittest.main()
