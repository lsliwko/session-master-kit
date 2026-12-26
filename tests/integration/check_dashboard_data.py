"""Integration checks of the dashboard data over HTTP: fixture server vs independent recomputation, cross-panel consistency, sanity, live read-only run."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dash_lib as D  # noqa: E402


def _rows():
	"""The session-stats rows of the fixture, read from its state folder."""
	f = D.fixture()
	with open(os.path.join(f.STATE, "session-stats.jsonl"), encoding="utf-8") as fh:
		return [json.loads(line) for line in fh if line.strip()]


def _age_s(row):
	"""Age in seconds of a stats row (its start is a naive UTC minute timestamp)."""
	import calendar
	return time.time() - calendar.timegm(time.strptime(row["start"], "%Y-%m-%dT%H:%M"))


def check_routes():
	"""Dashboard server routes: page at /v2/dashboard (/ redirects there), server-id, favicon, kit-update answer; unknown route is 404; the API panels agree with `--json`."""
	base = D.server()
	for page in ("/", "/v2/dashboard"):
		status, body = D.get(page)
		assert status == 200 and b'x-data="dash"' in body, "page %s %s" % (page, status)
	assert D.get("/api/server-id")[0] == 200
	assert D.get("/favicon.png")[0] == 200
	assert D.get("/api/v2/kit/update")[0] == 200
	assert D.get("/nope")[0] == 404
	assert D.get("/api/snapshot")[0] == 404
	assert D.get("/api/v2/agents/zzz-unknown/output")[0] == 404
	cli = D.api_snapshot()
	meta = D.api("/meta")
	assert (meta["project"], meta["kit_version"]) == (cli["project"], cli["kit_version"]), meta
	tasks = D.api("/panels/tasks")
	assert sorted(t["id"] for t in tasks["open"]) == sorted(int(re.match(r"T(\d+)", s).group(1)) for s in cli["open_tasks"]), "tasks panel differs from --json"
	assert sorted(q["id"] for q in D.api("/panels/questions")["open"]) == sorted(int(re.match(r"Q(\d+)", s).group(1)) for s in cli["open_questions"]), "questions panel differs"
	assert [p["name"] for p in D.api("/panels/processes")["rows"]] == [p["name"] for p in cli["procs"]], "processes panel differs from --json"
	assert D.api("/panels/savings")["savings"] == cli["guard_savings"], "savings panel differs from --json"
	return "PASS", "routes ok, %s" % base


def check_totals_recomputed():
	"""Totals/by_provider/usage windows equal an independent sum over the stats rows; cache hit % and USD add up."""
	snap = D.api_snapshot()
	rows = _rows()
	t = snap["totals"]
	assert t["transcripts"] == len(rows), (t["transcripts"], len(rows))
	assert t["total_in"] == sum(r["total_in"] for r in rows)
	assert t["fresh"] == sum(r["fresh"] for r in rows)
	assert t["cache_read"] == sum(r["cache_read"] for r in rows)
	assert abs(t["cache_hit_pct"] - round(100.0 * t["cache_read"] / t["total_in"], 1)) <= 0.1, t
	bp = snap["by_provider"]
	assert sum(v["sessions"] for v in bp.values()) == t["transcripts"]
	assert sum(v["fresh"] for v in bp.values()) == t["fresh"] and sum(v["total_in"] for v in bp.values()) == t["total_in"]
	assert abs(sum(v["est_usd"] for v in bp.values()) - t["est_usd"]) < 0.02, (bp, t["est_usd"])
	for name, days in (("daily", 1), ("weekly", 7)):
		win = [r for r in rows if _age_s(r) <= days * 86400]
		w = snap["usage_windows"][name]
		assert w["fresh"] == sum(r["fresh"] for r in win), (name, w["fresh"])
		assert w["total_in"] == sum(r["total_in"] for r in win), name
		assert w["sessions"] == sum(1 for r in win if r["kind"] == "session"), name
		assert w["agents"] == sum(1 for r in win if r["kind"].startswith("agent")), name
	return "PASS", "%d rows, fresh %d" % (len(rows), t["fresh"])


def check_panels_add_up():
	"""Task groups, agent rows and the usage windows carry the same token totals; % shares and hour buckets are consistent."""
	snap = D.api_snapshot()
	for name, key in (("daily", "daily_tokens"), ("weekly", "weekly_tokens")):
		fresh = snap["usage_windows"][name]["fresh"]
		assert sum(g[key] for g in snap["tokens_by_task_group"]) == fresh, (name, "groups vs window")
		assert sum(a[key] for a in snap["tokens_by_agent"]) == fresh, (name, "agents vs window")
	usd = sum(g["daily_usd"] for g in snap["tokens_by_task_group"])
	assert abs(usd - snap["usage_windows"]["daily"]["est_usd"]) < 0.05 * max(1, len(snap["tokens_by_task_group"])), (usd, snap["usage_windows"]["daily"])
	for key in ("all", "claude", "gemini", "gpt"):
		series = snap["token_usage_30d_by_provider"][key]
		assert len(series) == 720, (key, len(series))
		epochs = [b["epoch"] for b in series]
		assert all(b - a == 3600 for a, b in zip(epochs, epochs[1:])), key + " epochs not hourly"
		assert epochs[-1] <= time.time() and epochs[-1] > time.time() - 7200, key + " last bucket not current"
		for b in series:
			assert b["fresh"] == b["input"] + b["cache_creation"] + b["output"], b
		assert snap["hourly_tokens_24h_by_provider"][key] == series[-24:], key
	allb = snap["token_usage_30d_by_provider"]["all"]
	for field in ("input", "output", "cache_read", "fresh", "requests"):
		parts = sum(b[field] for p in ("claude", "gemini", "gpt") for b in snap["token_usage_30d_by_provider"][p])
		assert parts == sum(b[field] for b in allb), "all != sum of providers for " + field
	g = {x["group"]: x for x in snap["tokens_by_task_group"]}
	assert sum(x["open"] for x in g.values()) == len(snap["open_tasks"]), "open tasks across groups"
	return "PASS", "groups/agents/windows agree, 720 hourly buckets"


def check_tasks_questions():
	"""Open/done tasks and questions agree between the lists, the detail records, the groups and the API panels; filters of the data hold."""
	snap = D.api_snapshot()
	ids = [int(re.match(r"T(\d+)", s).group(1)) for s in snap["open_tasks"]]
	assert sorted(t["id"] for t in snap["tasks_detail"]) == sorted(ids), (ids, [t["id"] for t in snap["tasks_detail"]])
	assert len(set(ids)) == len(ids), "duplicate open tasks"
	done = [t["id"] for t in snap["recent_done_tasks"]]
	assert not set(done) & set(ids), "task both open and done"
	assert sorted(done) == [5, 6], done
	by_state = {t["id"]: t for t in snap["tasks_detail"]}
	assert by_state[3]["state"] == "paused" or "paused" in json.dumps(by_state[3]).lower(), "paused task not marked paused"
	qids = [int(re.match(r"Q(\d+)", s).group(1)) for s in snap["open_questions"]]
	assert sorted(q["id"] for q in snap["questions_detail"]) == sorted(qids), qids
	assert 3 not in qids, "answered question still open"
	panel = D.api("/panels/tasks")
	assert sorted(t["id"] for t in panel["open"]) == sorted(ids), ("api open tasks", panel["open"])
	assert sorted(t["id"] for t in panel["recent_done"]) == sorted(done), ("api done tasks", panel["recent_done"])
	assert sorted(q["id"] for q in D.api("/panels/questions")["open"]) == sorted(qids)
	states = {t["id"]: t["state"] for t in panel["open"] + panel["recent_done"]}
	assert states[3] == "paused" and states[4] == "prerelease" and states[2] == "in_progress", states
	return "PASS", "%d open, %d done, %d questions" % (len(ids), len(done), len(qids))


def check_sanity():
	"""No NaN/inf/negative numbers and no future timestamps in the snapshot; the API panels show no `NaN`/`undefined` text."""
	snap = D.api_snapshot()
	bad = D.bad_numbers(snap)
	assert not bad, "bad numbers: " + "; ".join(bad[:8])
	now = time.time() + 120
	for b in snap["token_usage_30d_by_provider"]["all"]:
		assert b["epoch"] <= now, "future bucket"
	for row in _rows():
		assert _age_s(row) > -120, "future stats row %s" % row["start"]
	for panel in ("context", "efficiency", "providers", "task-groups", "agents", "tasks", "questions", "sqlite", "savings"):
		text = json.dumps(D.api("/panels/" + panel))
		for token in ("NaN", "Infinity", "undefined", "[object Object]"):
			assert token not in text, "panel %s shows %r" % (panel, token)
	return "PASS", "snapshot and API panels clean"


def _task_only_totals(project, tooling, generated_at):
	"""Sum allocations from current revision records when the runner has no usage records."""
	from smk.base import timefmt
	from smk.ledger import records, revisions
	questions = Path(os.environ.get("MASTER_QUESTIONS_FILE") or tooling.get("questions_file", "docs/open-questions.md"))
	path = Path(project) / (os.environ.get("MASTER_LEDGER_FILE") or tooling.get("ledger_file") or questions.with_name("ledger.jsonl"))
	now = timefmt.parse_local(generated_at)
	totals = {"daily": 0, "weekly": 0}
	for row in records.active(revisions.load(path)):
		if not isinstance(row, dict) or row.get("kind") != "t" or row.get("event") != "tokens" or not str(row.get("id")).isdigit():
			continue
		ts = timefmt.parse_local(row.get("ts"))
		if ts is not None and now - 7 * 86400 <= ts < now + 60:
			tokens = int(row.get("tokens") or 0)
			totals["weekly"] += tokens
			if ts >= now - 86400:
				totals["daily"] += tokens
	return totals


def check_live_readonly():
	"""Read-only run of the candidate dashboard against real project state: sanity and internal consistency."""
	import itlib
	proj = itlib.PROJECT
	env = {k: v for k, v in os.environ.items() if k not in ("SESSION_MASTER_DIR", "CLAUDE_MASTER_DIR")}	# the real state folder, not the runner's temp one
	env.update(SESSION_MASTER_PROJECT_DIR=proj, CLAUDE_PROJECT_DIR=proj, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1", SMK_QUOTA_CACHE_ONLY="1")
	# An installed session-master-kit directory always uses its parent as the project.
	with tempfile.TemporaryDirectory(prefix="candidate-dashboard-", dir=itlib.TMP) as tmp:
		kit = os.path.join(tmp, "kit")
		shutil.copytree(D.KIT, kit, ignore=shutil.ignore_patterns(".state", "__pycache__"))
		dash = os.path.join(kit, "dashboard.py")
		r = subprocess.run([sys.executable, "-I", dash, "--json"], env=env, cwd=proj, capture_output=True, timeout=150)
	if r.returncode:
		return "FAIL", "--json exit %d: %s" % (r.returncode, r.stderr.decode("utf-8", "replace")[-300:])
	snap = json.loads(r.stdout.decode("utf-8"))
	bad = D.bad_numbers(snap)
	assert not bad, "bad numbers in live snapshot: " + "; ".join(bad[:8])
	ids = {int(re.match(r"T(\d+)", s).group(1)) for s in snap["open_tasks"]}
	assert ids == {t["id"] for t in snap["tasks_detail"]}, "live open tasks vs detail"
	# A project ledger can retain task allocations even when this machine has no corresponding usage history.
	task_only = None
	if not snap["totals"]["transcripts"] and not any(
			t["measured"]["runs"] or t["estimated"]["rows"] for t in snap["token_totals"].values()):
		task_only = _task_only_totals(proj, itlib.CONFIG.get("tooling", {}), snap["generated_at"])
	for name, key in (("daily", "daily_tokens"), ("weekly", "weekly_tokens")):
		fresh = snap["usage_windows"][name]["fresh"]
		totals = snap["token_totals"][name]
		assert fresh == totals["total"] == totals["measured"]["tokens"] + totals["estimated"]["tokens"], (name, fresh, totals)
		groups = sum(g[key] for g in snap["tokens_by_task_group"])
		if task_only is None:
			assert groups == fresh, "live groups %d vs %s window %d" % (groups, name, fresh)
		else:
			assert fresh == 0, name
			assert groups == task_only[name], "live groups %d vs %s ledger %d" % (groups, name, task_only[name])
		agents = sum(a[key] for a in snap["tokens_by_agent"])
		assert abs(agents - fresh) <= 0.02 * max(fresh, 1), "live agent rows %d vs %s window %d (> 2 %%)" % (agents, name, fresh)
	bp = snap["by_provider"]
	counted = sum(v["sessions"] + v.get("reviews", 0) for v in bp.values())
	assert counted == snap["totals"]["transcripts"], "live provider sessions %d vs transcripts %d" % (counted, snap["totals"]["transcripts"])
	return "PASS", "%d open tasks, %d transcripts" % (len(ids), snap["totals"]["transcripts"])


def check_weekly_chart_labels():
	"""The weekly series' last bar label is today's date, the one the heatmap below it shows as its newest day (bars are calendar days)."""
	usage = D.api("/usage/tokens?range=7d")
	labels, rows = [b["label"] for b in usage["series"]], usage["heatmap"]["rows"]
	assert labels and rows, (labels, rows)
	today, label = time.strftime("%Y-%m-%d"), time.strftime("%b %d")	# the heatmap rows are dates, the bar labels short days
	assert rows[0] == today, "heatmap newest day %s is not today %s" % (rows[0], today)
	assert labels[-1] == label, "BUG weekly series labels %s end at %s but the heatmap's newest day is %s" % (labels, labels[-1], rows[0])
	return "PASS", "series %s..%s" % (labels[0], labels[-1])


def check_decision_export_writers():
	"""Separate master guards sharing one ledger publish both decisions to the same file."""
	import itlib
	f = D.fixture()
	with tempfile.TemporaryDirectory(dir=f.TMP) as folder:
		root = Path(folder)
		ledger = root / "ledger.jsonl"
		from smk.ledger import revisions
		revisions.append(ledger, by="fixture", project="home", ts="2026-01-01T00:00:00+00:00",
		                 op="watermark", put={"next/Q": 9001})
		env = dict(f.ENV, MASTER_LEDGER_FILE=str(ledger), MASTER_QUESTIONS_FILE=str(root / "questions.md"),
		           MASTER_TASKS_FILE=str(root / "tasks.md"))
		base = [sys.executable, "-I", f.MASTER]
		auto = "import sys; sys.path.insert(0, sys.argv[1]); import master; master._submod('question_topics').set_auto(9001, True)"
		for command in (base + ["q-add", "--title", "First", "--topic", "Shared", "First prompt"],
		                base + ["q-add", "--title", "Second", "--topic", "Shared", "Second prompt"],
		                [sys.executable, "-I", "-c", auto, f.KIT]):	# the dashboard's export switch
			master_state = str(root / "writer-0")
			rc, result = itlib.run(command, env=dict(env, SESSION_MASTER_DIR=master_state, CLAUDE_MASTER_DIR=master_state), cwd=f.PROJ)
			assert rc == 0, result
		path = Path(f.PROJ) / "docs" / "decisions" / "decisions-Q9001.md"
		processes = []
		try:
			for worker, answer in enumerate(("First decision", "Second decision")):
				state = str(root / f"writer-{worker}")
				processes.append(itlib.spawn(base + ["q-answer", str(9001 + worker), answer], cwd=f.PROJ,
				                            env=dict(env, SESSION_MASTER_DIR=state, CLAUDE_MASTER_DIR=state),
				                            stdout=subprocess.PIPE, stderr=subprocess.PIPE))
			for proc in processes:
				out, err = proc.communicate(timeout=20)
				assert proc.returncode == 0, (out, err)
			text = path.read_text(encoding="utf-8")
			assert "> First decision" in text and "> Second decision" in text, text
			assert len(list(path.parent.glob("decisions-Q9001*.md"))) == 1
		finally:
			for proc in processes:
				itlib.kill(proc)
			path.unlink(missing_ok=True)
	return "PASS", "two writers, two decisions, one file"


CHECKS = [
	("dashboard_routes", check_routes),
	("dashboard_totals_recomputed", check_totals_recomputed),
	("dashboard_panels_add_up", check_panels_add_up),
	("dashboard_tasks_questions", check_tasks_questions),
	("dashboard_sanity", check_sanity),
	("dashboard_weekly_chart_labels", check_weekly_chart_labels),
	("dashboard_decision_export_writers", check_decision_export_writers),
	("dashboard_live_readonly", check_live_readonly),
]
