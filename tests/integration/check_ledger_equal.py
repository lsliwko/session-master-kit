"""Compare the ledger of this kit with the released flat kit: the same long command sequence gives the same output and the same state, byte for byte.

    SMK_OLD_KIT=<folder of an older kit> python3 -I tests/integration/check_ledger_equal.py

Without SMK_OLD_KIT the check uses the released kit of the update check (SKIP when it is missing). Two projects get the same generated
sequence of write commands (tasks, questions, answers, tokens, pauses, blocks, releases) until the ledger holds at least MIN_EVENTS events;
then read commands (lists, shows, histories, statistics, reports) run on isolated copies of the final state. The comparison uses
the original command order and the state trees (ledger, views, chats) captured before any reads.
Times, process ids and temporary names are normalised as in check_project_layouts.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)
from itlib import modules, tkit, wrap as _wrap  # noqa: E402
import check_project_layouts as L  # noqa: E402

MIN_EVENTS = 2000
COMMANDS = 2800
CATS = ["art", "code", "docs", "test"]
_DUR = re.compile(r"\b\d+(\.\d+)?(ms|s|m|h|min)\b|(?<=median time to close )\d+(?:\.\d+)? h\b|\b[0-9a-f]{32}\b")


def _n(text, base):
	"""TEXT normalised as in the layout check, with durations (they depend on the speed of the run) replaced."""
	text = re.sub(r"(?m)^(T\d+ open )\d+(?:\.\d+)? s$", r"\1<dur>", text)
	return _DUR.sub("<dur>", L.norm(text, base))


def sequence(seed=7, count=COMMANDS):
	"""Deterministic list of [args] of write commands (numbers refer to entries created earlier; errors are part of the comparison)."""
	rnd = random.Random(seed)
	cmds = [["claim", "harness"]]
	tasks, questions = 0, 0
	projects = ["", "--project extra"]
	for i in range(count):
		r = rnd.random()
		proj = projects[i % 2].split()
		if tasks < 6 or r < 0.14:
			tasks += 1
			cmds.append(["t-add", "--title", "Task %d" % tasks] + (["--category", CATS[tasks % 4]] if tasks % 4 == 0 else []) + proj + ["Do thing number %d with łódź" % tasks])
		elif questions < 4 or r < 0.26:
			questions += 1
			cmds.append(["q-add", "--title", "Quest %d" % questions] + (["--default", "a"] if questions % 3 == 0 else []) + proj + ["Question %d?" % questions])
		else:
			t, q = rnd.randint(1, max(tasks, 1)), rnd.randint(1, max(questions, 1))
			cmds.append(rnd.choice([
				["t-status", str(t), "doing: step %d" % i], ["t-status", str(t), "doing: other %d" % i], ["t-pause", str(t), "reason %d" % i], ["t-resume", str(t)],
				["t-block", str(t), "--on", "Q%d" % q, "note"], ["t-tokens", str(t), str(rnd.randint(1000, 90000)), "--seconds", str(rnd.randint(5, 900)), "--model", "m%d" % (i % 3), "--agent", "a%d" % (i % 4)],
				["t-amend", str(t), "more %d" % i], ["t-size", str(t), "--files", str(i % 7), "--plus", str(i), "--minus", str(i // 2)], ["t-done", str(t), "result %d" % i],
				["t-reopen", str(t), "--reason", "again %d" % i], ["t-prerelease", str(t), "pre"], ["t-postrelease", str(t), "post"], ["t-set", str(t), "--category", CATS[i % 4]],
				["t-wait", str(t), "start", "--reason", "question"], ["t-wait", str(t), "end"], ["t-link", str(t), "--q", str(q)], ["t-check", str(t), "--run", "r%d" % i, "--passed", "3", "--failed", str(i % 2)],
				["q-edit", str(q), "--title", "Edited %d" % i], ["q-reply", str(q), "--ask", "reply %d" % i], ["q-answer", str(q), "answer %d" % i], ["q-reopen", str(q), "more %d?" % i],
				["q-handled", str(q), "noted"], ["q-topic", str(q), "topic%d" % (i % 4)], ["q-read", str(q)], ["q-cost", str(q), "--tokens", str(i * 10)], ["q-asked", str(q)],
				["q-ask", "--topic", "t%d" % (i % 3), "Author asks %d" % i], ["q-done", str(q), "closed %d" % i], ["q-review", str(q), "approve", "A"],
				["t-redo", str(t), "--reason", "redo %d" % i], ["t-spend", str(t), "--usd", "1.5"], ["post", "--from", "w", "report %d" % i],
			]))
	return cmds


READS = [["t-list"], ["t-list", "--all"], ["t-list", "--flat"], ["t-list", "--full"], ["t-list", "--paused"], ["q-list"], ["q-list", "--all"], ["q-list", "--full"],
         ["ledger-stats"], ["report", "--days", "7"], ["report", "--by", "task"], ["report", "--by", "questions"], ["tokens"], ["status"], ["inbox"]]


def reads(counts):
	"""Read commands: the fixed list plus shows and histories of the first, middle and last entries."""
	out = list(READS)
	for n in (1, 2, 5, counts // 3, counts // 2, counts):
		out += [["q-show", str(n)], ["t-show", str(n)], ["t-history", str(n)], ["q-history", str(n)], ["t-trace", str(n), "--json"]]
	return out


def _run_one(kind_dir, kit_src, cmds, result):
	"""Build the layout 'several' in KIND_DIR with KIT_SRC, run CMDS; store (results, trees, events) in RESULT."""
	import subprocess
	proj, extras, kit = L.fixture("several", kind_dir, kit_src, "several")
	env = L.env_for(kind_dir, extras)
	out = []
	for args in cmds:
		r = subprocess.run([sys.executable, "-I", os.path.join(kit, "master.py")] + args, cwd=proj, env=env, text=True, capture_output=True, timeout=120, errors="replace")
		out.append((" ".join(args), r.returncode, _n(r.stdout, kind_dir), _n(L.trace_end(r.stderr), kind_dir)))
	trees = {}
	for sub in ("root", "w/other", "w/proj/docs"):
		p = os.path.join(kind_dir, sub)
		if os.path.isdir(p):
			trees[sub] = {k: _DUR.sub("<dur>", v.decode("utf-8", "replace")) for k, v in L.tree(p, kind_dir).items()}
	events = 0
	for sub in trees.values():
		for rel, data in sub.items():
			if rel.endswith("ledger.jsonl"):
				events += data.count("\n")
	result["failed"] = [(c, e[:80]) for c, rc, o, e in out if rc]
	result.update(out=out, trees=trees, events=events)


NEW = L.NEW_KIT


def _where(a, b):
	"""Text that shows the first place where A and B differ."""
	a, b = (a.decode("utf-8", "replace") if isinstance(a, bytes) else a), (b.decode("utf-8", "replace") if isinstance(b, bytes) else b)
	i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
	return "at %d\n  old: %r\n  new: %r" % (i, a[max(0, i - 60):i + 120], b[max(0, i - 60):i + 120])


def _read_copy(base, target):
	"""Give a reader its own writable state, rebasing the fixture paths in its configuration and registries."""
	shutil.copytree(base, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("pycache", "__pycache__"))
	provider = modules()[0]
	old_id, new_id = (provider.project_id(os.path.join(root, "w", "proj")) for root in (base, target))
	for rel in ("w/proj/session-master-kit/session-master-config.json", "w/proj/docs/ledger.jsonl.views.json",
	            "root/proj/project.json", "root/machine/projects.json", "root/machine/masters.json"):
		path = os.path.join(target, rel)
		if os.path.isfile(path):
			with open(path, encoding="utf-8") as f:
				data = f.read()
			with open(path, "w", encoding="utf-8") as f:
				f.write(data.replace(json.dumps(base)[1:-1], json.dumps(target)[1:-1]).replace(old_id, new_id))


def _read_batch(base, commands):
	"""Run a batch of reads on an isolated copy and preserve each command's original position."""
	import subprocess
	out = []
	with tempfile.TemporaryDirectory(prefix="smk-read-") as tmp:
		target = os.path.realpath(tmp)
		_read_copy(base, target)
		proj = os.path.join(target, "w", "proj")
		env = L.env_for(target, {"SESSION_MASTER_STATE_ROOT": os.path.join(target, "root")})
		L._VERSIONS[target] = L._VERSIONS[base]
		try:
			for i, args in commands:
				r = subprocess.run([sys.executable, "-I", os.path.join(proj, "session-master-kit", "master.py")] + args,
				                   cwd=proj, env=env, text=True, capture_output=True, timeout=120, errors="replace")
				out.append((i, (" ".join(args), r.returncode, _n(r.stdout, target), _n(L.trace_end(r.stderr), target))))
		finally:
			L._VERSIONS.pop(target, None)
	return out


def _read_pass(base, commands):
	"""Share at most four readers per version, leaving half the CPU budget for the other version."""
	workers = min(4, max(1, tkit.worker_count() // 2))
	indexed = list(enumerate(commands))
	with ThreadPoolExecutor(workers) as pool:
		batches = [pool.submit(_read_batch, base, indexed[i::workers]) for i in range(min(workers, len(indexed)))]
		return [row for _, row in sorted(item for batch in batches for item in batch.result())]


def _side(src, count=COMMANDS):
	"""One independent replay. Preserve every write dependency and snapshot before the read pass."""
	with tempfile.TemporaryDirectory(prefix="smk-led-") as tmp:
		base = os.path.realpath(tmp)
		result = {}
		_run_one(base, src, sequence(count=count), result)
		result["out"].extend(_read_pass(base, reads(max(4, int(count * 0.12)))))
		return result


def compare(old_kit, say=print, count=COMMANDS):
	"""Run both standalone replays and propagate errors from either one."""
	with ThreadPoolExecutor(2) as pool:
		old = pool.submit(_side, old_kit, count)
		new = pool.submit(_side, NEW, count)
		return _differences({"old": old.result(), "new": new.result()}, say)


def _differences(res, say):
	"""Compare every command, state file and the minimum event count."""
	diffs = []
	if len(res["old"]["out"]) != len(res["new"]["out"]):
		diffs.append("different command counts")
	for a, b in zip(res["old"]["out"], res["new"]["out"]):
		if a[1:] != b[1:]:
			diffs.append("command %s: exit %s/%s out %s\n  err %s" % (a[0], a[1], b[1], _where(a[2], b[2]), _where(a[3], b[3])))
	for sub in sorted(set(res["old"]["trees"]) | set(res["new"]["trees"])):
		fo, fn = res["old"]["trees"].get(sub, {}), res["new"]["trees"].get(sub, {})
		for rel in sorted(set(fo) | set(fn)):
			if rel.startswith(("pycache/", ".state/")) or rel.endswith(".views.json"):	# the views file holds hashes of views that carry times
				continue
			if fo.get(rel) != fn.get(rel):
				diffs.append("file %s/%s: %s" % (sub, rel, "only old" if rel not in fn else "only new" if rel not in fo else "differs " + _where(fo[rel], fn[rel])))
	events = res["new"]["events"]
	if events < MIN_EVENTS:
		diffs.append("only %d events (need %d): raise COMMANDS" % (events, MIN_EVENTS))
	say("%s ledger equal: %d commands, %d events, %d differences" % ("PASS" if not diffs else "FAIL", len(res["new"]["out"]), events, len(diffs)))
	for d in diffs[:12]:
		say("    " + d.replace("\n", "\n    "))
	return len(diffs)


def _shard(label):
	"""Return the normalized replay for the parent comparison."""
	from check_update_package import _old_root
	old = L.kit_folder(_old_root())
	return json.dumps(_side(old if label == "old" else NEW))


def _merge(parts):
	"""Reconstruct the single public result after both replays have succeeded."""
	lines = []
	total = _differences({k: json.loads(v) for k, v in parts.items()}, lines.append)
	return ("FAIL", "\n".join(lines)) if total else ("PASS", lines[0])


def _check():
	"""Integration check: the released flat kit and this kit give the same results and the same ledger files."""
	from check_update_package import _old_root
	lines = []
	total = compare(L.kit_folder(_old_root()), lines.append)
	assert not total, "\n".join(lines)
	return "%s" % lines[0]


_run = _wrap(_check)
_run.shards = {label: _wrap(lambda key=label: _shard(key)) for label in ("old", "new")}
_run.merge = _merge
_run.time_limit = 1500 if os.name == "nt" else 1200	# about 2800 commands with each kit, side by side
CHECKS = [("ledger_equal", _run)]


def main():
	"""Command line: SMK_OLD_KIT names the older kit (SELF = the same kit as old, to check that the check itself is deterministic). Returns the number of differences."""
	old = os.environ.get("SMK_OLD_KIT")
	if not old:
		print("SKIP check_ledger_equal: SMK_OLD_KIT is not set")
		return 0
	global NEW
	if os.environ.get("LEDGER_EQUAL_SELF"):
		NEW = L.kit_folder(old)
	total = compare(L.kit_folder(old), count=int(os.environ.get("LEDGER_EQUAL_COMMANDS", COMMANDS)))
	print("%s total differences: %d" % ("PASS" if not total else "FAIL", total))
	return total


if __name__ == "__main__":
	sys.exit(1 if main() else 0)
