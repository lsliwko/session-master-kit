#!/usr/bin/env python3
"""Isolated model routing, role limits and OpenCode metadata regressions."""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest import mock
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

KIT = Path(__file__).resolve().parents[2] / "session-master-kit"


def load(name):
    """Import the kit module NAME from its file."""
    return tkit.load_path("fixture_" + name, KIT / (name + ".py"))


class TestRouting(unittest.TestCase):
    """Tests for the provider routing of models and sessions."""
    def setUp(self):
        """Create the isolated environment (temp state folder, cleared provider variables)."""
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(mock.patch.dict(os.environ, {"HOME": str(self.root), "USERPROFILE": str(self.root), "XDG_DATA_HOME": str(self.root),
            "SESSION_MASTER_DIR": str(self.root), "MASTER_LEDGER_FILE": str(self.root / "ledger.jsonl")}, clear=True))
        self.d = load("dashboard")
        self.p = self.d.P
        self.m = self.d.M
        self.m.STATE = self.m.REPO = self.m.PROJECT = str(self.root)
        self.m.GUARD = str(self.root / "guard")
        self.m.CONFIG = {}
        self.m.read_lock = lambda: {"provider": "gpt"}
        self.d.PQ = self.d.MQ = None
        self.d._detect_provider_available = lambda pid: False
        self.p.probe_ollama_models = lambda: ("empty", [])
        self.settings = self.root / "general-settings.json"

    def test_ollama_manifests_without_home(self):
        """Unavailable home-directory metadata leaves the list of local manifests empty."""
        with mock.patch.object(Path, "expanduser", side_effect=RuntimeError("home unavailable")):
            self.assertEqual(self.p.provider("ollama").offered_models(), [])

    def test_opencode(self):
        """Check: opencode."""
        self.assertEqual(self.p.opencode_selected_model(), "")
        self.assertEqual(self.p.detect_provider_cmd("node /tmp/opencode-ai/bin/opencode run"), "opencode")
        with mock.patch.object(self.p.PC, "PLATFORM", "darwin"), \
                mock.patch.object(self.p.shutil, "which", side_effect=lambda name: name == "/opt/homebrew/bin/opencode"):
            self.assertTrue(self.p.detect_provider_available("opencode"))
        db = self.root / "opencode/opencode.db"
        db.parent.mkdir()
        name = "nvidia/nemotron-3-ultra-550b-a55b:free"
        now = int(time.time() * 1000)
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE session_v2(model TEXT, time_updated INTEGER, time_archived INTEGER)")
            conn.execute("INSERT INTO session_v2 VALUES (?, ?, NULL)", (json.dumps({"id": "old", "providerID": "p"}), now-31*86400000))
            conn.commit()
            self.assertEqual(self.p.opencode_selected_model(), "")
            conn.execute("INSERT INTO session_v2 VALUES (?, ?, NULL)", (json.dumps({"id": name, "providerID": "openrouter"}), now))
            conn.execute("INSERT INTO session_v2 VALUES (?, ?, 1)", ('{}', now+1))
            conn.commit()
        stamp = db.stat().st_mtime_ns + 10**9  # rows are kept while inode, size and time stay: a commit within one clock step keeps all three
        os.utime(db, ns=(stamp, stamp))
        pc = next(p for p in self.d._read_general_settings()["providers_catalog"] if p["id"] == "opencode")
        self.assertEqual(pc["available_models"], [])
        self.assertIn("openrouter/" + name, self.d._render_provider_model_availability(pc))
        self.assertIn("unverified", self.d._render_provider_model_availability(pc))

    def test_limits(self):
        """Check: limits."""
        gs = self.d._read_general_settings()
        self.assertEqual(len(gs["providers_catalog"]), 12)
        self.assertTrue(all(p["task_loop_enabled"] for p in gs["providers_catalog"]))
        for bad in ({"master_context": 0}, {"agent_context": -2}, {"master_context": True}, {"task_loop_enabled": "false"}):
            self.assertFalse(self.d._save_general_settings(provider_rules={"gpt": bad})[0])
        values = {"master_context": 82000, "agent_context": 27000, "task_loop_enabled": False}
        self.assertTrue(self.d._save_general_settings(provider_rules={"gpt": values})[0])
        self.assertTrue(self.d._save_general_settings(provider_rules={"gpt": {"instructions": "ok"}})[0])
        providers = {p["id"]: p for p in self.d._read_general_settings()["providers_catalog"]}
        self.assertEqual({k: providers["gpt"][k] for k in values}, values)
        self.assertTrue(providers["claude"]["task_loop_enabled"])
        with mock.patch.dict(os.environ, {"SESSION_MASTER_PROVIDER": "gpt"}):
            main = load("main-context-hook")
            agent = load("context-cap-hook")
            main.STATE = agent.STATE = str(self.root)
            self.assertEqual(main.limits_for()[0], 82000)
            self.assertEqual(agent.cap_for()[0], 27000)

    def test_justification(self):
        """Check: justification."""
        m = self.m
        m.TOOLING = {"template": str(KIT / "templates/brief-template.md"), "briefs_dir": "briefs"}
        m.plugin_event = m.load_warnings = lambda *a, **k: None
        m.plugin_lines = lambda *a, **k: []
        m.master_blocks = lambda *a, **k: False
        m.current_fence_token = lambda: 1
        m.session_pid = lambda: None
        path = self.root / "ledger.jsonl"
        lf.append(path, dict(kind="t", event="add", id=1))
        reason = "We need to design a new storage contract"
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            m.brief("normal", provider="claude", register=False)
            self.assertIn("MODEL: sonnet", (self.root / "briefs/normal.md").read_text())
            for model in ("top", "deep", "opus", "fable", "claude-opus-4"):
                with self.assertRaises(m.KitError):
                    m.brief("denied", model=model, provider="claude", tasks=[1])
            with self.assertRaises(m.KitError):
                m.brief("denied", model="top", provider="gpt", tasks=[1,2], reason=reason, context_limit="150000")
            self.assertEqual(len(path.read_text().splitlines()), 1)
            for model in ("mid", "gpt-6.2-sol"):
                job = "normal-" + model
                m.brief(job, model=model, provider="gpt", register=False)
                brief = (self.root / "briefs" / (job + ".md")).read_text()
                self.assertIn("MODEL: gpt-6.2-sol", brief)
                self.assertNotIn("MODEL: gpt-6.2-sol (reason:", brief)
            for model in ("top", "deep", "gpt-6.3-astra"):
                with self.subTest(model=model), self.assertRaisesRegex(m.KitError, "--model-reason"):
                    m.brief("denied", model=model, provider="gpt", tasks=[1])
            for tier in ("top", "deep"):
                m.brief("design-" + tier, model=tier, provider="gpt", tasks=[1], reason=reason, context_limit="150000")
                event = lf.facts(path)[-1]
                self.assertEqual((event["event"], event["model"], event["tier"], event["reason"]),
                                 ("model_reason", "gpt-6.3-astra", tier, reason))

    def test_overrides(self):
        """Check: overrides."""
        prior = {"provider_rules": {"gpt": {"activities": ["editing"], "instructions": "keep"}},
                 "quota_thresholds": {"warn_below_pct": 22}}
        self.settings.write_text(json.dumps(prior))
        values = {"gpt": {"mid": "custom-mid", "deep": "custom-deep"}}
        ok, result = self.d._save_general_settings(model_tiers=values)
        self.assertTrue(ok, result)
        gs = result["general_settings"]
        settings = self.p.saved_settings(self.root, {})
        self.assertEqual(settings["provider_rules"], prior["provider_rules"])
        self.assertEqual(settings["quota_thresholds"], prior["quota_thresholds"])
        self.assertEqual(self.p.resolve_model_tier("mid", "gpt", {}, settings), "custom-mid")
        self.assertEqual(self.p.resolve_model_tier("top", "gpt", {}, settings), "gpt-6.3-astra")
        self.assertEqual(self.p.premium_tier("custom-deep", "gpt", gs["model_tiers"]), "deep")

    def test_premium_tier_ties_and_cross_provider(self):
        """Check: premium tier ties and cross provider."""
        t = self.p.model_tiers({}, {})
        self.assertIsNone(self.p.premium_tier("claude-sonnet-4", "kiro", t))  # kiro mid == top: mid wins
        self.assertEqual(self.p.premium_tier("top", "kiro", t), "top")
        self.assertEqual(self.p.premium_tier("claude-opus-4", "kiro", t), "deep")
        self.assertIsNone(self.p.premium_tier("sonnet", "claude", t))
        self.assertEqual(self.p.premium_tier("opus", "claude", t), "top")
        # target provider's own default names are never flagged via another provider's top tier (override case)
        t2 = self.p.model_tiers({"model_tiers": {"claude": {"mid": "pro"}}}, {})
        self.assertIsNone(self.p.premium_tier("pro", "claude", t2))
        for model, tier in (("gpt-6.2-sol", None), ("gpt-6-luna", None),
                            ("gpt-6.3-astra", "top"), ("top", "top"), ("deep", "deep")):
            with self.subTest(model=model):
                self.assertEqual(self.p.premium_tier(model, "gpt", t), tier)

    def test_codex_context_tiers(self):
        """Classify the offered Codex models consistently in context tuning and the dashboard."""
        tiers = self.p.model_tiers()
        models = {"gpt-6.3-astra": "top", "gpt-6.2-astra": "top", "gpt-6.2-sol": "mid",
                  "gpt-6.1-terra": "mid", "gpt-6.1-sol": "mid", "gpt-6-astra": "top",
                  "gpt-6-sol": "mid", "gpt-6-luna": "light", "gpt-5.6-luna": "light"}
        for model, tier in models.items():
            with self.subTest(model=model):
                self.assertEqual(self.d.CT.model_tier(model, "gpt", tiers), tier)
                self.assertEqual(self.d._model_tier(model, "gpt"), tier)
        self.assertEqual(self.p.family_tier("gpt-5.6-luna"), "light")

    def test_codex_context_windows(self):
        """Prefer specific GPT-6 windows and retain the historical defaults."""
        model_window = self.d.CT.model_window
        self.assertEqual(model_window("openai/gpt-6.2-sol-2026-12-15"), 500000)
        for model in ("gpt-6.1-sol", "gpt-6.1-terra"):
            self.assertEqual(model_window(model), 500000, model)
        for model in ("gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna"):
            self.assertEqual(model_window(model), 272000, model)
        self.assertEqual(model_window("gpt-6.2-sol", {"gpt-6": 300000, "gpt-6.2-sol": 450000}), 450000)
        for model, window in (("gpt-5-mini", 400000), ("codex-mini", 400000), ("openai/o3", 200000)):
            self.assertEqual(model_window(model), window, model)

    def test_activity_metadata_survives_rule_updates(self):
        """Check: activity metadata survives rule updates."""
        legacy = {"activities": ["review", "custom"], "agent_context": 90000,
                  "task_loop_enabled": False, "legacy_tag": "keep"}
        self.settings.write_text(json.dumps({"provider_rules": {"gpt": legacy}}))
        for update in ({"provider_rules": {"gpt": {"instructions": "Review", "complexity": "high"}}},
                       {"provider_rules": {"gpt": {"instructions": "", "complexity": "", "activities": []}}},
                       {"apply_default_rules": True}):
            ok, result = self.d._save_general_settings(**update)
            self.assertTrue(ok, result)
            rule = result["general_settings"]["provider_rules"]["gpt"]
            self.assertNotIn("activities", rule)
            saved = json.loads(self.settings.read_text())["provider_rules"]["gpt"]
            for key, value in legacy.items():
                self.assertEqual(saved[key], value)
        self.assertTrue(self.d._save_general_settings(provider_rules={"gpt": None})[0])
        self.assertNotIn("gpt", json.loads(self.settings.read_text())["provider_rules"])

    def test_dashboard_tier_changes(self):
        """Check: dashboard tier changes."""
        self.m.CONFIG["model_tiers"] = {"gpt": {"mid": "project-mid"}}
        save = self.d._save_general_settings
        ok, result = save(model_tiers={"gpt": {"mid": "custom-mid"}, "claude": {"top": "custom-top"}})
        self.assertTrue(ok, result)
        ok, result = save(model_tiers={"gpt": {"light": " custom/light:1 "}})
        self.assertTrue(ok, result)
        gs = self.d._read_general_settings()
        catalog = {pc["id"]: pc["model_tiers"] for pc in gs["providers_catalog"]}
        self.assertEqual(catalog, gs["model_tiers"])
        self.assertEqual(catalog["gpt"]["mid"], "custom-mid")
        self.assertEqual(catalog["gpt"]["light"], "custom/light:1")
        self.assertEqual(catalog["claude"]["top"], "custom-top")
        defaults = gs["default_model_tiers"]["gpt"]
        self.assertEqual(defaults["mid"], "project-mid")
        ok, result = save(model_tiers={"gpt": defaults})
        self.assertTrue(ok, result)
        self.assertEqual(result["general_settings"]["model_tiers"]["gpt"], defaults)
        saved = json.loads(self.settings.read_text())["model_tiers"]
        self.assertNotIn("gpt", saved)
        self.assertEqual(saved["claude"]["top"], "custom-top")
        self.m.CONFIG["model_tiers"]["gpt"]["mid"] = "new-project-mid"
        self.assertEqual(self.d._read_general_settings()["model_tiers"]["gpt"]["mid"], "new-project-mid")
        before = self.settings.read_bytes()
        for invalid in ([], {"unknown": {}}, {"gpt": []}, {"gpt": {"bad": "id"}},
                        {"gpt": {"mid": ""}}, {"gpt": {"mid": 3}}, {"gpt": {"top": "bad model"}},
                        {"gpt": {"mid": "valid", "deep": "x" * 121}}):
            with self.subTest(invalid=invalid):
                self.assertFalse(save(model_tiers=invalid)[0])
                self.assertEqual(self.settings.read_bytes(), before)



if __name__ == "__main__":
    unittest.main()
