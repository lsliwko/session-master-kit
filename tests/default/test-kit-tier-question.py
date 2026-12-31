#!/usr/bin/env python3
"""Tier question at claim (any OS, Python 3.12+, stdlib only): an enabled provider whose tier table has no usable model gets ONE open
question with a recommendation per missing tier; no repeat while open or after an answer for the same tier set; disabled providers,
empty lists and the default configuration add nothing. Usage: python3 test-kit-tier-question.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kittierq-")
atexit.register(shutil.rmtree, T, ignore_errors=True)


ok = tkit.ok


PR = os.path.join(T, "proj")
shutil.copytree(SRC, PR, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(PR, ".claude"), exist_ok=True)
D = os.path.join(T, "docs")
os.makedirs(D)
STATE = os.path.join(T, "state")
os.makedirs(STATE)
QV = os.path.join(D, "q.md")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=PR, CLAUDE_MASTER_DIR=STATE, CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1",
           MASTER_NO_STATS="1", MASTER_QUESTIONS_FILE=QV, MASTER_TASKS_FILE=os.path.join(D, "t.md"),
           MASTER_LEDGER_FILE=os.path.join(D, "ledger.jsonl"), SESSION_MASTER_KIT_LEDGER_OK="1", PYTHONIOENCODING="utf-8",
           SESSION_MASTER_PROVIDER="claude")
ENV.pop("MASTER_TASK_PROJECT", None)


def run(*args, **env):
	"""Run master.py with ARGS in the isolated project; return (exit code, stdout, stderr)."""
	r = subprocess.run([sys.executable, "-I", os.path.join(PR, "session-master-kit", "master.py")] + list(args),
	                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(ENV, **env), cwd=PR, timeout=600)
	return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def settings(doc):
	"""Write the dashboard general settings of the isolated project."""
	with open(os.path.join(STATE, "general-settings.json"), "w", encoding="utf-8") as f:
		json.dump(doc, f)


def tier_qs():
	"""Return the question blocks of the view that came from the tier check."""
	try:
		text = open(QV, encoding="utf-8").read()
	except OSError:
		return []
	return [b for b in text.split("### Q")[1:] if "Where: tier-models:" in b]


def claim():
	"""Run claim and return the exit code."""
	rc, out, err = run("claim", "tq")
	if rc != 0:
		print(out + err)
	return rc


# --- unit: tier_gaps
P = tkit.load_path("tq_providers", tkit.kit_path("providers", root=SRC))
ok(P.tier_gaps("claude") == {}, "default tiers of claude are all in its known list: no gap")
ok(P.tier_gaps("claude", settings={"model_tiers": {"claude": {"top": "opus-9", "light": "haiku-9"}}})
   == {"top": "claude-opus-5-6", "light": "claude-haiku-5-5"}, "names not in the list: gaps with the family recommendation")
for ver in ("5-6", "5-5"):
	saved = {"model_tiers": {"claude": {"top": "claude-opus-" + ver, "mid": "claude-sonnet-" + ver}}}
	ok(P.tier_gaps("claude", settings=saved) == {}, "a saved %s choice is a usable model" % ver)
ok(P.tier_gaps("claude", settings={"model_tiers": {"claude": {"mid": "sonnet-9"}}}) == {"mid": "claude-sonnet-5-6"}, "mid: newest sonnet recommended")
ok(P.tier_gaps("claude", settings={"model_tiers": {"claude": {"top": "opus-9"}}}, models=[]) == {}, "empty list: no gap")
ok(P.tier_gaps("claude", settings={"model_tiers": {"claude": {"top": "opus-9"}}}, models=["foo"])
   == {"top": "", "mid": "", "light": "", "deep": ""}, "no model fits: gap with an empty recommendation")
ok(set(P.tier_gaps("no-such-provider", models=["claude-opus-5-5"])) == {"top", "mid", "light", "deep"}, "tier table without names: every tier missing")
ok(P.tier_gaps("gemini") == {}, "default tiers of gemini are all in its known list: no gap")
ok(P.tier_gaps("gemini", settings={"model_tiers": {"gemini": {"light": "flash_lite"}}}).get("light") is None,
   "alias flash_lite matches gemini-3.5-flash-lite (underscore read as hyphen)")

# --- claim: default configuration adds nothing
ok(claim() == 0 and not tier_qs(), "default configuration: no question")

# --- missing tiers: one question with both tiers and the recommendations
settings({"model_tiers": {"claude": {"top": "opus-9", "mid": "sonnet-9"}}})
ok(claim() == 0 and len(tier_qs()) == 1, "two missing tiers: one question")
q = (tier_qs() or [""])[0]
ok("tier(s) top, mid" in q and "top=claude-opus-5-6" in q and "mid=claude-sonnet-5-6" in q and "model_tiers.claude" in q,
   "question lists both tiers, the recommendations and the setting key")
ok("(OK =): (a)" in q, "default is the recommendation (a)")
claim()
ok(len(tier_qs()) == 1, "second claim while open: no second question")

# --- answered: not asked again for the same set, asked for a new set
n = q.split(" ", 1)[0]
run("q-answer", n, "keep as is")
claim()
ok(len(tier_qs()) == 1, "answered question is not asked again for the same set")
settings({"model_tiers": {"claude": {"top": "opus-9", "mid": "sonnet-9", "light": "haiku-9"}}})
claim()
ok(len(tier_qs()) == 2, "a different missing set asks again")

# --- disabled provider: gemini session, claude enabled only
missing_gemini_tier = {"model_tiers": {"gemini": {"top": "gemini-missing-model"}}}
settings(dict(missing_gemini_tier, follow_master_only=False, enabled_providers=["claude"]))
before = len(tier_qs())
run("claim", "tq", SESSION_MASTER_PROVIDER="gemini")
ok(len(tier_qs()) == before, "provider that is not enabled (gemini) adds no question")
settings({})
run("claim", "tq", SESSION_MASTER_PROVIDER="gemini")
ok(len(tier_qs()) == before, "enabled gemini with default tiers adds no question")
settings(missing_gemini_tier)
run("claim", "tq", SESSION_MASTER_PROVIDER="gemini")
ok(len(tier_qs()) == before + 1 and "tier-models:gemini:" in open(QV, encoding="utf-8").read(), "enabled gemini with names outside its list asks")

# --- empty list in the configuration: no question
cfg = os.path.join(PR, "session-master-config.json")
doc = {"provider_models": {"claude": []}}
json.dump(doc, open(cfg, "w", encoding="utf-8"))
settings({"model_tiers": {"claude": {"top": "opus-77"}}})
before = len(tier_qs())
claim()
ok(len(tier_qs()) == before, "configured empty list: no question")

print("FAILS: %d" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
