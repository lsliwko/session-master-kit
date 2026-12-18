"""Compare two trusted kit folders on identical synthetic inputs, without a server or model calls."""
import argparse
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import kit as fixture  # noqa: E402
sys.path.pop(0)

# Measure CPU in the process doing the work. Wall time includes interpreter startup.
PROBE = """
import atexit, runpy, sys, time
start = time.process_time()
atexit.register(lambda: print('CPU', time.process_time() - start, file=sys.stderr))
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def seed_project(root, source, seed):
	"""Prepare fixed source files and usage records under a disposable home."""
	kit = root / "session-master-kit"
	fixture.copy_kit(kit, source)
	for name in ("src", "state"):
		(root / name).mkdir()
	(kit / "session-master-config.json").write_text(json.dumps({"code_search": {"roots": ["src"]},
	    "helper_llm": {"enabled": False}}), encoding="utf-8")
	rng = random.Random(seed)
	queries = []
	with (root / "state/session-stats.jsonl").open("w", encoding="utf-8") as stats:
		for i in range(40):
			path = "src/sample_%02d.py" % i
			symbol = "calculate_%08x" % rng.getrandbits(32)
			body = f"def {symbol}(x):\n    return x + {i}\n"
			(root / path).write_text(body + "# example\n" * 120, encoding="utf-8")
			queries.append((symbol, path))
			stats.write(json.dumps(dict(kind="agent", start=f"2025-01-01T00:{i:02}:00Z", file=f"example-{i}.jsonl",
			                            duration_s=20, fresh=rng.randint(100, 5000), requests=3)) + "\n")
	return queries


def measure(source, seed, repeats):
	"""Measure one cold hook followed by warm hook, lookup and snapshot runs."""
	with tempfile.TemporaryDirectory(prefix="kit-bench-") as work:
		root = Path(work) / "project"
		root.mkdir()
		queries = seed_project(root, source, seed)
		home = str(Path(work) / "home")
		Path(home).mkdir()
		env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
		env.update(HOME=home, USERPROFILE=home, TMPDIR=work, TEMP=work, TMP=work, SESSION_MASTER_PROJECT_DIR=str(root),
		           SESSION_MASTER_DIR=str(root / "state"), MASTER_NO_STATS="1", MASTER_NO_SELF_TEST="1",
		           MASTER_NO_PLUGINS="1", MASTER_NO_CAFFEINE="1", SESSION_MASTER_HELPER_LLM="0")
		times = {}

		def sample(name, *args, payload="", accepted=(0,)):
			"""Run a fresh isolated interpreter and collect elapsed milliseconds."""
			cmd = [sys.executable, "-I", "-X", "utf8", "-c", PROBE, "session-master-kit/" + args[0], *args[1:]]
			start = time.perf_counter()
			p = subprocess.run(cmd, cwd=root, env=env, input=payload, capture_output=True, timeout=60, encoding="utf-8")
			elapsed = time.perf_counter() - start
			if p.returncode not in accepted or "\nCPU " not in "\n" + p.stderr:
				raise ValueError(f"{name} exited {p.returncode} {p.stderr[-400:]}")
			cpu = float(p.stderr.rsplit("CPU ", 1)[1])
			times.setdefault(name, []).append((elapsed * 1000, cpu * 1000))
			return p.stdout

		payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": queries[0][1]}, "cwd": str(root)})
		sample("cold_hook", "master.py", "hook", payload=payload)
		sample("index", "code-search.py", "index")
		hits = chars = 0
		for i in range(repeats):
			symbol, path = queries[i % len(queries)]
			out = sample("lookup", "code-search.py", "def", symbol, "--no-index", accepted=(0, 1))
			hits += path in out.replace("\\", "/") and symbol in out
			chars += len(out)
			sample("warm_hook", "master.py", "hook", payload=payload)
			if not json.loads(sample("snapshot", "dashboard.py", "--json")):
				raise ValueError("empty dashboard snapshot")
		medians = {}
		for name, pairs in times.items():
			wall, cpu = zip(*pairs)
			medians[name] = dict(n=len(pairs), wall=round(median(wall), 3), cpu=round(median(cpu), 3))
		return {"version": (source / "VERSION").read_text(encoding="utf-8").strip(), "hits": hits,
		        "lookup_tokens_estimate": (chars + 3) // 4, "medians_ms": medians}


def main():
	"""Report raw medians and signed changes without timing thresholds."""
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("baseline", type=Path)
	parser.add_argument("current", type=Path)
	parser.add_argument("--seed", type=int, default=42)
	parser.add_argument("--repeats", type=int, default=5)
	args = parser.parse_args()
	if args.repeats < 1:
		parser.error("use a positive repeat count")
	try:
		before, after = [measure(p.resolve(), args.seed, args.repeats) for p in (args.baseline, args.current)]
	except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
		parser.error(str(exc))
	deltas = {name: {k: round(row[k] - before["medians_ms"][name][k], 3) for k in ("wall", "cpu")}
	          for name, row in after["medians_ms"].items()}
	print(json.dumps(dict(seed=args.seed, queries=args.repeats, baseline=before, current=after,
	                      change_ms=deltas, hit_change=after["hits"] - before["hits"]), indent=2))


if __name__ == "__main__":
	main()
