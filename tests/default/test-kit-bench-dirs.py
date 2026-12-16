#!/usr/bin/env python3
"""Benchmark output folder tests (any OS, Python 3.8+, stdlib only): benchmark/offline.py writes its fact-sheet cache and results and
benchmark/live_ab.py its results into the per-user bench folder ($SESSION_MASTER_BENCH_DIR, $XDG_CACHE_HOME, ~/.cache), never into
the kit checkout; --out and --cache-dir still win; .gitignore ignores output inside the checkout.
Usage: python3 test-kit-bench-dirs.py KIT_PROJECT_ROOT"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile

SRC = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if os.path.isdir(SRC) and not os.path.isfile(os.path.join(SRC, "INSTRUCTIONS.md")):
	sys.exit("not a kit checkout (no INSTRUCTIONS.md): " + SRC)
T = tempfile.mkdtemp(prefix="kitbench-")
atexit.register(shutil.rmtree, T, ignore_errors=True)  # also after a failed run
fails = 0


def ok(cond, what, detail=""):
	"""Print PASS/FAIL for one check (DETAIL only on FAIL) and count failures."""
	global fails
	print(("PASS " if cond else "FAIL ") + what)
	if not cond:
		fails += 1
		if detail:
			print("    " + detail.replace("\n", "\n    "))


KIT = os.path.join(T, "kit")
shutil.copytree(SRC, KIT, ignore=shutil.ignore_patterns(".git", "__pycache__", ".DS_Store", ".cache", "results"))
PROJ = os.path.join(T, "proj")
os.makedirs(PROJ)
with open(os.path.join(PROJ, "CLAUDE.md"), "w") as f:
	f.write("project notes\n")
TDIR = os.path.join(T, "transcripts")
os.makedirs(TDIR)
with open(os.path.join(TDIR, "sess.jsonl"), "w") as f:
	f.write(json.dumps({"type": "assistant", "message": {"id": "m1", "model": "test-model", "role": "assistant", "content": [],
	                    "usage": {"input_tokens": 1, "cache_creation_input_tokens": 2, "cache_read_input_tokens": 3, "output_tokens": 4}}}) + "\n")


def offline(env_extra, *args):
	"""Run the copied benchmark/offline.py on the fixture with ENV_EXTRA; return (exit code, output)."""
	env = dict(os.environ, **env_extra)
	for k in ("SESSION_MASTER_BENCH_DIR", "XDG_CACHE_HOME"):
		if k not in env_extra:
			env.pop(k, None)
	r = subprocess.run([sys.executable, "-I", os.path.join(KIT, "benchmark", "offline.py"), "--project", PROJ, "--transcripts", TDIR,
	                    "--jobs", "1", "--quiet"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, timeout=120)
	return r.returncode, r.stdout.decode("utf-8", "replace")


def files(d):
	"""Return the sorted file names below folder D (empty when missing)."""
	out = []
	for root, _, names in os.walk(d):
		out += [os.path.relpath(os.path.join(root, n), d) for n in names]
	return sorted(out)


BD = os.path.join(T, "benchdir")
rc, out = offline({"SESSION_MASTER_BENCH_DIR": BD})
res, cache = files(os.path.join(BD, "results")), files(os.path.join(BD, "cache"))
ok(rc == 0 and len([n for n in res if n.endswith(".md")]) == 1 and len([n for n in res if n.endswith(".json")]) == 1,
   "offline.py writes its results into $SESSION_MASTER_BENCH_DIR/results", out + str(res))
ok(len(cache) >= 1, "offline.py caches fact sheets in $SESSION_MASTER_BENCH_DIR/cache", str(cache))
ok(not os.path.exists(os.path.join(KIT, "benchmark", ".cache")) and not os.path.exists(os.path.join(KIT, "benchmark", "results")),
   "nothing is written into the kit checkout's bench folder", str(files(os.path.join(KIT, "benchmark"))))

XDG = os.path.join(T, "xdg")
rc, out = offline({"XDG_CACHE_HOME": XDG})
ok(rc == 0 and files(os.path.join(XDG, "session-master-kit", "bench", "results")), "without the variable the results go to $XDG_CACHE_HOME/session-master-kit/bench", out)

OUT, CD = os.path.join(T, "out"), os.path.join(T, "cd")
rc, out = offline({"SESSION_MASTER_BENCH_DIR": os.path.join(T, "unused")}, "--out", OUT, "--cache-dir", CD)
ok(rc == 0 and files(OUT) and files(CD) and not os.path.exists(os.path.join(T, "unused")), "--out and --cache-dir win over the bench folder", out)
rc, out = offline({"SESSION_MASTER_BENCH_DIR": os.path.join(T, "nocache")}, "--no-cache")
ok(rc == 0 and not os.path.exists(os.path.join(T, "nocache", "cache")), "--no-cache writes no cache", out)

# live_ab.py: only its default result folder is checked (a dry run builds fixtures and calls nothing)
spec_env = dict(os.environ, SESSION_MASTER_BENCH_DIR=os.path.join(T, "live"))
r = subprocess.run([sys.executable, "-I", "-c", "import runpy; g = runpy.run_path(%r); print(g['default_bench_dir']())"
                    % os.path.join(KIT, "benchmark", "live_ab.py")],
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=spec_env, timeout=60)
got = r.stdout.decode("utf-8", "replace").strip().splitlines()
ok(r.returncode == 0 and got and got[-1] == os.path.join(T, "live"), "live_ab.py uses the same bench folder for its results", "\n".join(got))
with open(os.path.join(KIT, "benchmark", "live_ab.py"), encoding="utf-8") as f:
	src = f.read()
ok('os.path.join(default_bench_dir(), "results")' in src and 'os.path.join(HERE, "results")' not in src, "live_ab.py --out defaults to <bench dir>/results")

with open(os.path.join(KIT, ".gitignore"), encoding="utf-8") as f:
	gi = f.read().split()
ok("benchmark/.cache/" in gi and "benchmark/results/" in gi, ".gitignore ignores output inside the checkout")

shutil.rmtree(T, ignore_errors=True)
print("ALL PASS" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
