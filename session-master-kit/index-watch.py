#!/usr/bin/env python3
"""index-watch: background re-index of the code and docs search indexes every N seconds (default 10).

  index-watch.py start [--every 10]   start the watcher (detached, nice 19); no-op when one already runs
  index-watch.py stop [--restart]     stop it and record that this was on purpose (--restart: a start follows); it also stops
                                      by itself when its pid in the state file is removed or replaced
  index-watch.py status               running pid, interval, last round, last error
  index-watch.py run [--every 10]     the loop itself, in the foreground (what `start` launches)

Each round runs `code-search.py index` and `doc-search.py index` (incremental by mtime: well under a second when nothing
changed) with SMK_SEARCH_NO_METRICS=1, so the rounds write no rows to sqlite-metrics.jsonl (the metrics show queries only).
A round that is still busy delays the next one; rounds never overlap. Queries keep their own fallback (a quiet index first when
the last one is older than 15 s) for the time the watcher is not running.
The example plugin examples/plugins/rag_index.py starts it on claim, session start and every prompt.
Project: $SESSION_MASTER_PROJECT_DIR (or a provider's *_PROJECT_DIR), else the folder above `session-master-kit/`, else the cwd.
State: <state dir>/rag-index-watch.json (pid, every, started, last round, last error, mono = monotonic clock at the last round,
stopped = true after `stop`); log <state dir>/rag-index-watch.log
(errors only, trimmed to 200 lines). Run with `python3 -I`.
"""
import argparse
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = ("code-search.py", "doc-search.py")
DEFAULT_EVERY = 10


def _providers():
    """Load providers/__init__.py next to this script (no bytecode written)."""
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = _KL.spec("session_master_providers", os.path.join(HERE, "providers", "__init__.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


def project_root():
    """The project folder: environment override, else the folder above an installed `session-master-kit/`, else the cwd."""
    P = _providers()
    return P.env_project_dir() or P.project_dir(HERE)


def state_dir():
    """The kit state folder of the project (environment override, configuration "state_dir", else ~/.cache/claude-master/<project>)."""
    P = _providers()
    root = project_root()
    try:
        cfg = P.load_config(root, os.path.join(root, "session-master-kit"))
    except Exception:
        cfg = {}
    return P.state_dir(root, cfg)


ROOT = project_root()
STATE = os.path.join(state_dir(), "rag-index-watch.json")
LOG = os.path.join(state_dir(), "rag-index-watch.log")


def read_state():
    """The watcher state record, or {} when missing or unreadable."""
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_state(rec):
    """Write the state record atomically (temp file + rename)."""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f)
    PC.replace_atomic(tmp, STATE)


def alive(pid):
    """True when process PID exists and runs this index-watch.py (not the watcher of another project)."""
    if not PC.pid_alive(pid):
        return False
    cmd = PC.command_line_of(pid)
    return True if cmd is None else any(PC.names_path(cmd, p) for p in (os.path.abspath(__file__), os.path.realpath(__file__)))


def running():
    """PID of the live watcher, or None."""
    pid = read_state().get("pid")
    return pid if pid and alive(pid) else None


def log_error(text):
    """Append one error line to the log, trimmed to the last 200 lines; never raises."""
    try:
        lines = []
        if os.path.exists(LOG):
            with open(LOG, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()[-199:]
        lines.append(time.strftime("%Y-%m-%d %H:%M:%S ") + text.replace("\n", " | ")[:500])
        with open(LOG, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def one_round():
    """Run every index script once; returns the error text, or "" when all succeeded."""
    env = dict(os.environ, SMK_SEARCH_NO_METRICS="1", SESSION_MASTER_PROJECT_DIR=ROOT)
    errs = []
    scope = ["--project", "all"] if _providers().project_registry(HERE) else []
    for s in SCRIPTS:
        try:
            r = subprocess.run([sys.executable, "-I", os.path.join(HERE, s), "index", *scope], cwd=ROOT, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600, **PC.text_kwargs())
            if r.returncode:
                errs.append("%s exit %d: %s" % (s, r.returncode, (r.stderr or "").strip()[-300:]))
        except Exception as e:
            errs.append("%s: %s" % (s, e))
    return "; ".join(errs)


def cmd_run(a):
    """The loop: one round every A.every seconds until the state file names another pid (or none)."""
    PC.lower_priority()
    rec = {"pid": os.getpid(), "every": a.every, "started": time.time(), "mono": time.monotonic(), "last_round": None, "last_ms": None,
           "last_error": ""}
    write_state(rec)
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    while not stop:
        if read_state().get("pid") != os.getpid():
            break  # stopped or replaced
        t0 = time.time()
        err = one_round()
        if err:
            log_error(err)
        cur = read_state()
        if cur.get("pid") != os.getpid():
            break
        cur.update(last_round=time.time(), mono=time.monotonic(), last_ms=int((time.time() - t0) * 1000), last_error=err)
        write_state(cur)
        end = t0 + a.every
        while not stop and time.time() < end:
            time.sleep(min(1.0, max(0.05, end - time.time())))
    if read_state().get("pid") == os.getpid():
        cur = read_state()
        cur["pid"] = None
        write_state(cur)


def cmd_start(a):
    """Start the detached watcher unless one runs; prints its pid."""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".lock", "a+") as guard:  # check and spawn under one lock: two starts never run two watchers
        if not PC.lock_ex(guard, timeout=30):
            sys.exit("index-watch: another start holds the lock for 30 s; nothing started")
        pid = running()
        if pid:
            print("index-watch: running pid %s" % pid)
            return
        p = subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "run", "--every", str(a.every)], cwd=ROOT,
                             env=dict(os.environ, SESSION_MASTER_PROJECT_DIR=ROOT),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **PC.detach_kwargs())
        if read_state().get("pid") != p.pid:  # the next start sees the new watcher at once, before it has written its own record
            write_state({"pid": p.pid, "every": a.every, "started": time.time(), "last_round": None, "last_ms": None, "last_error": ""})
        print("index-watch: started pid %d (every %d s)" % (p.pid, a.every))


def cmd_stop(a):
    """Stop the watcher (SIGTERM and clear the pid in the state file); without A.restart the state says that it must stay stopped."""
    rec = read_state()
    pid = rec.get("pid")
    rec.update(pid=None, stopped=not a.restart)
    if os.path.exists(STATE):
        write_state(rec)
    if pid and alive(pid):
        PC.stop_process(pid)
        print("index-watch: stopped pid %s" % pid)
    else:
        print("index-watch: not running")


def cmd_status(a):
    """Print pid, interval, age of the last round, its duration and the last error."""
    rec = read_state()
    pid = running()
    if not pid:
        print("index-watch: not running")
        return
    lr = rec.get("last_round")
    age = "%.0f s ago" % (time.time() - lr) if lr else "none yet"
    print("index-watch: running pid %s, every %s s, last round %s (%s ms)%s" % (
        pid, rec.get("every"), age, rec.get("last_ms"), ", last error: " + rec["last_error"] if rec.get("last_error") else ""))


def main():
    """Command-line entry: start, stop, status, run."""
    ap = argparse.ArgumentParser(description="Background re-index of code-search and doc-search.")
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name, f in (("start", cmd_start), ("run", cmd_run)):
        p = sp.add_parser(name)
        p.add_argument("--every", type=int, default=DEFAULT_EVERY)
        p.set_defaults(f=f)
    p = sp.add_parser("stop")
    p.add_argument("--restart", action="store_true", help="a start follows: the maintenance may start the watcher again")
    p.set_defaults(f=cmd_stop)
    sp.add_parser("status").set_defaults(f=cmd_status)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
