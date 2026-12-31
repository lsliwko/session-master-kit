#!/usr/bin/env python3
"""Tasks bound to ONE provider (any OS, Python 3.12+, stdlib only): t-add / t-set --only-provider (set, clear, validate), the tasks view
line and the ledger replay (old ledgers load as before), t-list display and filter, the derived BLOCKED state (unknown, not allowed,
disabled, not installed, quota used up; usable again = runnable; unknown quota does not block), the override conflict, `brief --task`,
`t-provider-check` (the agent brief hook), the task loop, `t-progress --next`, the dashboard (task data, start, add, edit) and API v2.
Usage: python3 test-kit-only-provider.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ledger_fixture as lf
import kit as tkit  # noqa: E402  (shared test helper)
import fixture_cli
sys.path.pop(0)

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitonlyprov-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run


ok = tkit.ok


HOME = os.path.join(T, "home")
STATE = os.path.join(T, "state")
P = os.path.join(T, "proj")
os.makedirs(HOME)
os.makedirs(STATE)
shutil.copytree(SRC, P, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store"))
os.makedirs(os.path.join(P, ".claude"), exist_ok=True)
D = os.path.join(T, "docs")
os.makedirs(D)
QF, TF, LEDGER = os.path.join(D, "q.md"), os.path.join(D, "t.md"), os.path.join(D, "ledger.jsonl")
open(QF, "w").write("# Open questions\n\n## Open\n\n## Answered\n\n")
open(TF, "w").write("# Open tasks\n\n## Open\n\n## Done\n\n")
ENV = dict(os.environ, CLAUDE_PROJECT_DIR=P, SESSION_MASTER_PROJECT_DIR=P, CLAUDE_MASTER_DIR=STATE, SESSION_MASTER_DIR=STATE,
           CLAUDE_SESSION_PID=str(os.getpid()), MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
           MASTER_QUESTIONS_FILE=QF, MASTER_TASKS_FILE=TF, MASTER_LEDGER_FILE=LEDGER, SESSION_MASTER_KIT_LEDGER_OK="1",
           SESSION_MASTER_PROVIDER="claude", AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1", PYTHONIOENCODING="utf-8",
           HOME=HOME, USERPROFILE=HOME, CODEX_HOME=os.path.join(HOME, ".codex"))
for _k in ("MASTER_TASK_PROJECT", "CLAUDE_RAG_DIR"):
	ENV.pop(_k, None)
KIT = os.path.join(P, "session-master-kit")


def run(*args, env=None):
	"""Run master.py with ARGS in the isolated project (ENV plus the optional EXTRA environment); return (exit code, stdout + stderr)."""
	execute = fixture_cli.run if args[:1] == ("t-list",) else subprocess.run
	r = execute([sys.executable, "-I", tkit.kit_path("master", folder=KIT)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
	                   env=dict(ENV, **(env or {})), cwd=P, timeout=120)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def settings(follow, enabled=()):
	"""Write the Providers settings of the state folder: follow the master only, or an explicit list."""
	with open(os.path.join(STATE, "general-settings.json"), "w", encoding="utf-8") as f:
		json.dump({"follow_master_only": follow, "enabled_providers": list(enabled)}, f)


def installed(*names):
	"""Make exactly the providers NAMES look installed on this machine (their home folders exist in the test HOME)."""
	for prov, folder in (("claude", ".claude"), ("gpt", ".codex"), ("gemini", ".gemini")):
		path = os.path.join(HOME, folder)
		if prov in names:
			os.makedirs(path, exist_ok=True)
		elif os.path.isdir(path):
			shutil.rmtree(path)


def view():
	"""Return the text of the generated tasks view."""
	return open(TF, encoding="utf-8").read()


def events():
	"""Return the ledger events."""
	return lf.facts(LEDGER)


def python(code):
	"""Run CODE in a Python subprocess inside the kit folder with the test environment; return stdout + stderr."""
	r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, %r)\n%s" % (KIT, code)], stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=900)
	return (r.stdout + r.stderr).decode("utf-8", "replace")


run("ledger-import")
installed("claude", "gpt")
settings(False, ["claude", "gpt"])
run("t-add", "--title", "Plain task", "No binding")
rc, out = run("t-add", "--title", "Codex only", "--only-provider", "gpt", "Needs the gpt provider")
ok(rc == 0 and "added T2" in out, "t-add --only-provider gpt: " + out)
ev = [e for e in events() if e.get("event") == "add" and e.get("id") == 2][0]
ok(ev.get("only_provider") == "gpt", "the add event holds only_provider")
ok("- Only provider: gpt\n" in view() and "- Only provider" not in view().split("### T2")[0], "the tasks view shows `- Only provider: gpt` for T2 only")
rc, out = run("t-add", "--title", "Bad", "--only-provider", "nosuch", "x")
ok(rc != 0 and "unknown provider" in out and "T3" not in view(), "an unknown provider is refused and nothing is added: " + out)
rc, out = run("t-add", "--title", "Bad", "--only-provider", "none", "x")
ok(rc != 0 and "T3" not in view(), "t-add --only-provider none is refused: " + out)

# set, change, clear
rc, out = run("t-set", "1", "--only-provider", "claude")
ok(rc == 0 and "only_provider=claude" in out and "- Only provider: claude" in view(), "t-set N --only-provider claude binds an existing task: " + out)
run("t-set", "1", "--only-provider", "gpt")
ok(view().count("- Only provider: gpt") == 2 and "- Only provider: claude" not in view(), "t-set changes the binding")
rc, out = run("t-set", "1", "--only-provider", "none")
ok(rc == 0 and view().count("- Only provider") == 1, "t-set --only-provider none clears it: " + out)
rc, out = run("t-set", "1", "--only-provider", "nosuch")
ok(rc == 2 and "unknown provider" in out, "t-set with an unknown provider exits 2: " + out)
rc, out = run("t-set", "9", "--only-provider", "gpt")
ok(rc != 0 and "T9" in out, "t-set of an unknown task is refused")
rc, out = run("t-set", "2", "--category", "code")
ok(rc == 0 and "- Only provider: gpt" in view(), "an unrelated t-set keeps the binding")

# ledger replay: rebuild from the events, old ledger (no field) loads as before
sys.path.insert(0, KIT)
os.environ.update(ENV)
import master as _master  # noqa: E402
lg = _master._submod("ledger")
opn, _ = lg.ledger_replay("t", events())
ok(any("- Only provider: gpt" in b for b in opn if b.startswith("### T2")) and not any("Only provider" in b for b in opn if b.startswith("### T1")),
   "a replay of the ledger events keeps the binding (T2) and not for T1")
old = [{k: v for k, v in e.items() if k != "only_provider"} for e in events()]
opn, _ = lg.ledger_replay("t", old)
ok(len(opn) == 2 and not any("Only provider" in b for b in opn), "a ledger without the field replays as before")
ok(lg.task_facts(old)[2].get("only_provider") is None, "task_facts of an old ledger has no only_provider")

# derived BLOCKED state: every reason, usable again, unknown quota
pq = tkit.load_path("only_provider_quota_test", tkit.kit_path("provider_quota", folder=KIT))
usable = lambda prov, **kw: pq.provider_usable(prov, STATE, {}, **kw)
os.environ.update(HOME=HOME, USERPROFILE=HOME, AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1")
ok(usable("gpt", master_provider="claude") == (True, ""), "usable: installed, listed, no quota data (unknown quota does not block)")
okk, why = usable("nosuch")
ok(not okk and "unknown provider" in why, "BLOCKED reason: unknown provider: " + why)
settings(True)
okk, why = usable("gpt", master_provider="claude")
ok(not okk and "not allowed" in why and "claude" in why, "BLOCKED reason: follow-master-only, not the master's provider: " + why)
ok(usable("claude", master_provider="claude")[0], "follow-master-only: the master's own provider is usable")
settings(False, ["claude"])
okk, why = usable("gpt", master_provider="claude")
ok(not okk and "disabled" in why, "BLOCKED reason: not in the explicit provider list: " + why)
settings(False, ["claude", "gpt"])
_detect = pq.P.detect_provider_available
pq.P.detect_provider_available = lambda prov: prov != "gpt"	# gpt looks uninstalled whatever the machine has on its PATH
okk, why = usable("gpt", master_provider="claude")
ok(not okk and "not installed" in why, "BLOCKED reason: not installed: " + why)
pq.P.detect_provider_available = _detect
pq.save_quota_override(STATE, "gpt", remaining_pct=1)
okk, why = usable("gpt", master_provider="claude")
ok(not okk and "quota is used up" in why, "BLOCKED reason: quota used up: " + why)
rc, out = run("t-list")
line = [l for l in out.splitlines() if l.startswith("T2 ")][0]
ok("[blocked]" in line and "only provider gpt, BLOCKED: gpt quota is used up" in line, "t-list shows the task as blocked with the reason: " + line)
ok([l for l in out.splitlines() if l.startswith("T1 ")][0].find("BLOCKED") < 0, "an unbound task is not blocked")
rc, out = run("t-list", "--full")
ok("- BLOCKED: gpt quota is used up" in out, "t-list --full shows the block reason")
pq.clear_quota_override(STATE, "gpt")
rc, out = run("t-list")
line = [l for l in out.splitlines() if l.startswith("T2 ")][0]
ok("BLOCKED" not in line and "only provider gpt" in line, "usable again: the task is no longer blocked and still bound: " + line)
rc, out = run("t-list", "--only-provider", "gpt")
ok(rc == 0 and [l[:3] for l in out.splitlines() if l.startswith("T")] == ["T2 "], "t-list --only-provider gpt lists only the bound task: " + out)
rc, out = run("t-list", "--only-provider", "claude")
ok(rc == 0 and "no open tasks" in out, "t-list --only-provider claude: nothing bound to it")
rc, out = run("t-pause", "2", "later")
pq.save_quota_override(STATE, "gpt", remaining_pct=1)
rc, out = run("t-list", "--flat")
ok("T2 [PAUSED" in out and "BLOCKED" not in [l for l in out.splitlines() if l.startswith("T2 ")][0], "a state the user set (paused) is not overwritten by BLOCKED")
run("t-resume", "2")

# override conflict
run("t-set", "1", "--pref-provider", "claude")
rc, out = run("t-set", "1", "--only-provider", "gpt")
ok(rc != 0 and "prefers provider claude" in out and "- Only provider" in view() and view().count("- Only provider") == 1, "t-set refuses a strict provider that contradicts the preferred one: " + out)
rc, out = run("t-set", "1", "--only-provider", "claude")
ok(rc == 0, "the same provider in both is fine: " + out)
run("t-set", "1", "--only-provider", "none")
run("t-set", "1", "--pref-provider", "")

# brief --task and t-provider-check
pq.clear_quota_override(STATE, "gpt")
brief = os.path.join(T, "brief.md")
rc, out = run("brief", "t2-demo", "--provider", "claude", "--task", "2", "--no-register", "--write", brief)
ok(rc != 0 and "T2 can only be run by provider gpt" in out and not os.path.exists(brief), "brief for another provider is refused, nothing written: " + out)
rc, out = run("brief", "t2-demo", "--provider", "gpt", "--task", "2", "--no-register", "--write", brief)
ok(rc == 0 and os.path.exists(brief), "brief for the bound provider works: " + out[-200:])
rc, out = run("brief", "t1-demo", "--provider", "claude", "--task", "1", "--no-register", "--write", os.path.join(T, "brief1.md"))
ok(rc == 0, "brief for an unbound task is not restricted: " + out[-200:])
pq.save_quota_override(STATE, "gpt", remaining_pct=1)
rc, out = run("brief", "t2-demo2", "--provider", "gpt", "--task", "2", "--no-register", "--write", os.path.join(T, "brief2.md"))
ok(rc != 0 and "T2 is BLOCKED" in out and "quota is used up" in out, "brief for the bound but unusable provider is refused with the reason: " + out)
pq.clear_quota_override(STATE, "gpt")
rc, out = run("t-provider-check", "--provider", "claude", "1,2")
ok(rc != 0 and "T2 can only be run by provider gpt" in out, "t-provider-check names the task and the needed provider: " + out)
rc, out = run("t-provider-check", "--provider", "gpt", "2")
ok(rc == 0 and "ok" in out, "t-provider-check passes for the bound provider")
rc, out = run("t-provider-check", "--provider", "claude", "1")
ok(rc == 0, "t-provider-check passes for an unbound task")
rc, out = run("t-provider-check", "2")
ok(rc != 0 and "usage" in out, "t-provider-check without --provider prints usage")

# agent brief hook: registered agent of the bound task, launched from a claude session
os.makedirs(os.path.join(P, "docs", "agent-status"), exist_ok=True)
run("agent-add", "--from", "tester", "t2-hookjob", "hook test", "--status", "docs/agent-status/t2-hookjob.md", "--task", "2")
payload = json.dumps({"tool_name": "Agent", "tool_input": {"description": "T2 hook", "model": "sonnet", "subagent_type": "general-purpose",
                      "prompt": "Read docs/hard-rules.md first. Status file: docs/agent-status/t2-hookjob.md\nSTOP AFTER: targeted checks."}, "hook_event_name": "PreToolUse"})
hook = lambda: subprocess.run([sys.executable, "-I", tkit.kit_path("agent-brief-hook", folder=KIT)], input=payload.encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=300)
r = hook()
ok("can only be run by provider gpt" in (r.stdout + r.stderr).decode("utf-8", "replace"), "the Agent hook denies a claude agent for a gpt-only task: " + (r.stdout + r.stderr).decode("utf-8", "replace")[:160])
run("agent-done", "t2-hookjob")
# `brief` dates the status file (t2-datedjob-20261221.md) while the agent stays registered as t2-datedjob
for status in ("docs/agent-status/t2-datedjob-20261221.md", None):
	run("agent-add", "--from", "tester", "t2-datedjob", "hook test", *(("--status", status) if status else ()), "--task", "2")
	dated = payload.replace("t2-hookjob", "t2-datedjob-20261221").replace("T2 hook", "dated hook")
	r = subprocess.run([sys.executable, "-I", tkit.kit_path("agent-brief-hook", folder=KIT)], input=dated.encode(), stdout=subprocess.PIPE,
	                   stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=300)
	text = (r.stdout + r.stderr).decode("utf-8", "replace")
	ok("can only be run by provider gpt" in text, "the Agent hook finds the task of a dated status file (%s): %s" % (status or "no status in the registry", text[:160]))
	run("agent-done", "t2-datedjob")
run("agent-add", "--from", "tester", "t1-datedjob", "hook test", "--status", "docs/agent-status/t1-datedjob-20261221.md", "--task", "1")
dated = payload.replace("t2-hookjob", "t1-datedjob-20261221").replace("T2 hook", "dated hook")
r = subprocess.run([sys.executable, "-I", tkit.kit_path("agent-brief-hook", folder=KIT)], input=dated.encode(), stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, env=ENV, cwd=P, timeout=300)
ok("missing T1" in (r.stdout + r.stderr).decode("utf-8", "replace"), "the task-name hint finds the task of a dated status file")
run("agent-done", "t1-datedjob")
run("agent-add", "--from", "tester", "t1-hookjob", "hook test", "--status", "docs/agent-status/t1-hookjob.md", "--task", "1")
payload = payload.replace("t2-hookjob", "t1-hookjob")
r = hook()
ok("only be run by provider" not in (r.stdout + r.stderr).decode("utf-8", "replace"), "the Agent hook lets an unbound task through")

# task loop and t-progress --next
# The completed hook fixture would reserve T2 for review instead of leaving it available.
os.replace(os.path.join(STATE, "procs.json"), os.path.join(STATE, "hook-procs.json"))
tp = tkit.load_path("task_progress_only_provider_test", os.path.join(SRC, "examples", "plugins", "task_progress.py"), register=True)
os.environ["MASTER_TASKS_FILE"] = TF
titles = tp._load_ledger_titles(P, _master)
ok(titles[2].get("only_provider") == "gpt" and not titles[1].get("only_provider"), "the loop reads the `- Only provider:` line of the tasks view")
loop = tp._loop_tasks(titles, [], 0, provider="claude")
ok(loop["pending"] == [1], "the loop of another provider does not push the bound task: %s" % loop)
loop = tp._loop_tasks(titles, [], 0, provider="gpt")
ok(sorted(loop["pending"]) == [1, 2], "the loop of the bound provider pushes it: %s" % loop)
loop = tp._loop_tasks(titles, [], 0, provider="gpt", unusable={"gpt": "quota is used up"})
ok(loop["pending"] == [1], "an unusable provider: the task is skipped, not pushed: %s" % loop)
rows = [{"task_id": 2, "state": "in_progress", "importance": "medium", "updated_at": 0, "note": ""}]
loop = tp._loop_tasks(titles, rows, 10 ** 6, 1200, provider="claude")
ok(2 not in loop["stalled"], "a bound task in progress is not reported stalled to another provider's loop")
loop = tp._loop_tasks(titles, rows, 10 ** 6, 1200, provider="gpt")
ok(2 in loop["stalled"], "...but to its own provider's loop")
ok(tp._unusable_providers(titles, types.SimpleNamespace(CONFIG={}, _submod=lambda n: pq), STATE, "claude") == {}, "no unusable provider while gpt is usable")
pq.save_quota_override(STATE, "gpt", remaining_pct=1)
bad = tp._unusable_providers(titles, types.SimpleNamespace(CONFIG={}, _submod=lambda n: pq), STATE, "claude")
ok(list(bad) == ["gpt"] and "quota is used up" in bad["gpt"], "_unusable_providers names the provider and the reason: %s" % bad)
pq.clear_quota_override(STATE, "gpt")
os.makedirs(os.path.join(KIT, "plugins"), exist_ok=True)
shutil.copy(os.path.join(SRC, "examples", "plugins", "task_progress.py"), tkit.kit_path("plugins/task_progress.py", folder=KIT))
run("t-pause", "1", "park it")
rc, out = run("t-progress", "--next")
ok(rc == 0 and "T2" not in out, "t-progress --next of a claude master never picks the gpt-only task: " + out)
rc, out = run("t-progress", "--next", env={"SESSION_MASTER_PROVIDER": "gpt"})
ok(rc == 0 and "T2" in out, "t-progress --next of a gpt master picks it: " + out)
run("t-resume", "1")

# dashboard: task data, start, add, edit
snap_out = python("import dashboard as D, json\nprint(json.dumps([[t['id'], t['state'], t['only_provider'], t['only_provider_blocked']] for t in D._collect_tasks_detail()[1]]))")
ok('[2, "idle", "gpt", ""]' in snap_out or '[2, "idle", "gpt", ""]' in snap_out.replace("],", "],"), "dashboard task data carries only_provider (not blocked while usable): " + snap_out[-200:])
pq.save_quota_override(STATE, "gpt", remaining_pct=1)
snap_out = python("import dashboard as D, json\nprint(json.dumps([[t['id'], t['state'], t['only_provider'], t['only_provider_blocked']] for t in D._collect_tasks_detail()[1]]))")
ok('[2, "blocked", "gpt", "gpt quota is used up' in snap_out, "dashboard shows the task as blocked with the reason: " + snap_out[-200:])
flag_out = python("import dashboard as D, json\nprint(json.dumps([t['id'] for t in D._collect_tasks_detail()[1] if t.get('blocked_by_provider')]))")
ok(flag_out.strip().endswith("[2]"), "only the task blocked by its provider carries blocked_by_provider: " + flag_out[-200:])
start_out = python("import dashboard as D\nprint(D._start_task(2))")
ok("False" in start_out and "BLOCKED" in start_out and "gpt quota is used up" in start_out, "dashboard Start refuses a blocked task: " + start_out[-200:])
pq.clear_quota_override(STATE, "gpt")
start_out = python("import dashboard as D\nprint(D._start_task(2))")
ok("True" in start_out and "Started T2" in start_out, "usable again: Start works: " + start_out[-250:])
run("t-status", "2", "open")
add_out = python("import dashboard as D\nprint(D._add_task('Dash only', 'text', provider='claude', only_provider='gpt'))")
ok("False" in add_out and "prefers provider claude" in add_out, "dashboard add refuses a contradicting preferred provider: " + add_out[-200:])
add_out = python("import dashboard as D\nprint(D._add_task('Dash only', 'text', only_provider='nosuch'))")
ok("False" in add_out and "unknown provider" in add_out, "dashboard add refuses an unknown provider: " + add_out[-200:])
add_out = python("import dashboard as D\nprint(D._add_task('Dash only', 'text', only_provider='gpt'))")
ok("True" in add_out and "'only_provider': 'gpt'" in add_out, "dashboard add binds the new task: " + add_out[-200:])
tid = [e for e in events() if e.get("event") == "add"][-1]["id"]
ok([e for e in events() if e.get("id") == tid and e.get("event") == "add"][0].get("only_provider") == "gpt", "the new task holds the binding in the ledger")
edit_out = python("import dashboard as D\nprint(D._edit_task(%d, 'Dash only', 'text', {'only_provider': ''}))" % tid)
ok("True" in edit_out and "- Only provider" not in view().split("### T%d" % tid)[1], "dashboard edit clears the binding: " + edit_out[-200:])
edit_out = python("import dashboard as D\nprint(D._edit_task(%d, 'Dash only', 'text', {'only_provider': 'claude', 'provider': 'gpt'}))" % tid)
ok("False" in edit_out and "prefers provider gpt" in edit_out, "dashboard edit refuses a contradicting pair: " + edit_out[-200:])
edit_out = python("import dashboard as D\nprint(D._edit_task(%d, 'Dash only', 'text', {'only_provider': 'claude'}))" % tid)
ok("True" in edit_out and "- Only provider: claude" in view().split("### T%d" % tid)[1], "dashboard edit binds a provider: " + edit_out[-200:])

# API v2: the task list items carry the fields; POST /tasks passes the field on
sys.path.insert(0, KIT)
import dashboard_api_v2 as api  # noqa: E402
import dashboard_render as dr  # noqa: E402
calls = []
api.D = types.SimpleNamespace(_view=dr, _add_task=lambda *a, **k: calls.append(k) or (True, {"ok": True}))
api.post_task(None, {"title": "x", "only_provider": "gpt"})
ok(calls and calls[0].get("only_provider") == "gpt", "POST /tasks hands only_provider to the dashboard")
item = api._task_list_item({"id": 2, "title": "t", "state": "blocked", "importance": "medium", "project": "X", "only_provider": "gpt",
                            "only_provider_blocked": "gpt quota is used up"})
ok(item["only_provider"] == "gpt" and item["only_provider_blocked"] == "gpt quota is used up" and item["view"]["progress"]["color"] == "warning",
   "the API task list item keeps both fields and shows blocked in the warning colour")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not tkit.failures() else "%d FAILED" % tkit.failures())
sys.exit(1 if tkit.failures() else 0)
