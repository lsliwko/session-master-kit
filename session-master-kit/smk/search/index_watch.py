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
import json
import os
import signal
import subprocess
import sys
import time

from smk.base.errors import KitError
from smk.session import identity
from smk.base import platform_compat as PC
try:
    import smk_kit_loader as _KL
except ImportError:
    import kit_loader as _KL

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(HERE, "index-watch.py")
SCRIPTS = ("code-search.py", "doc-search.py")
DEFAULT_EVERY = 10


def _providers():
    """Return the provider registry next to this script."""
    return _KL.providers(HERE)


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
    """Only an absent record permits an unguarded first launch."""
    status, rec, why = PC.state_files().load_json(STATE, dict)
    if status == "missing":
        return {}
    if status != "ok":
        raise KitError("index-watch: cannot verify ownership: " + why)
    return rec


def write_state(rec):
    """Atomically replace the state while holding its transition lock."""
    PC.state_files().write_file(STATE, json.dumps(rec))


def owner(rec):
    """Only the expected project, process incarnation and run command can own this record."""
    if rec.get("pid") is None:
        return "dead"
    return identity.service_state(rec, "index-watch", ROOT, SCRIPT, "run")


def running(rec):
    """Do not start a second watcher while the last one may still be running."""
    state = owner(rec)
    if state == "unknown" or (state == "alive" and rec.get("stopping")):
        raise KitError("index-watch: ownership or exit unconfirmed for pid %s" % rec.get("pid"))
    return rec["pid"] if state == "alive" else None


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


def one_round(stop):
    """Run every index script once; returns the error text, or "" when all succeeded."""
    env = dict(os.environ, SMK_SEARCH_NO_METRICS="1", SESSION_MASTER_PROJECT_DIR=ROOT)
    errs = []
    scope = ["--project", "all"] if _providers().project_registry(HERE) else []
    for s in SCRIPTS:
        if stop:
            break
        try:
            r = subprocess.run([sys.executable, "-I", os.path.join(HERE, s), "index", *scope], cwd=ROOT, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600, **PC.text_kwargs())
            if r.returncode:
                errs.append("%s exit %d: %s" % (s, r.returncode, (r.stderr or "").strip()[-300:]))
        except Exception as e:
            errs.append("%s: %s" % (s, PC.subprocess_error(e)))
    return "; ".join(errs)


def _record(pid, every, generation=None):
    """Bind a new run to a process before the child can begin indexing."""
    rec = identity.process_identity(pid, "index-watch", ROOT)
    rec.update(generation=generation or os.urandom(16).hex(), detached=bool(generation), every=every,
               started=time.time(), mono=time.monotonic(), last_round=None, last_ms=None, last_error="")
    owner = identity.env_owner()  # the master that started this service
    if owner:
        rec["owner"] = owner
    return rec


def cmd_run(a):
    """A detached child may only consume the reservation its parent committed."""
    PC.lower_priority()
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    with PC.state_files().locked(STATE):
        rec = read_state()
        if a.generation:
            if (rec.get("generation") != a.generation or rec.get("pid") != os.getpid()
                    or rec.get("stopping") or owner(rec) != "alive"):
                return
        else:
            if running(rec):
                raise KitError("index-watch: already running")
            rec = _record(os.getpid(), a.every)
            write_state(rec)

    def current():
        """A stop or replacement cancels all outstanding work for this generation."""
        cur = read_state()
        return not cur.get("stopping") and all(cur.get(k) == rec[k] for k in ("pid", "lstart", "project", "role", "generation"))

    def publish(**changes):
        """Never wait behind a stop which is itself waiting for this process to exit."""
        try:
            with PC.state_files().locked(STATE, wait=0):
                if current():
                    rec.update(changes)
                    write_state(rec)
        except PC.state_files().LockTimeout:
            pass

    while not stop and current():
        t0 = time.time()
        err = one_round(stop)
        if err:
            log_error(err)
        publish(last_round=time.time(), mono=time.monotonic(), last_ms=int((time.time() - t0) * 1000), last_error=err)
        end = t0 + a.every
        while not stop and time.time() < end:
            time.sleep(min(1.0, max(0.05, end - time.time())))
    publish(pid=None)


def cmd_start(a):
    """Serialize starts, including replacement of the exact generation inspected by maintenance."""
    with PC.state_files().locked(STATE):
        rec = read_state()
        if a.automatic and rec.get("stopped"):
            raise KitError("index-watch: stopped by operator")
        pid = running(rec)
        if pid and a.replace_generation and a.replace_generation == rec.get("generation"):
            _stop(rec, True)
        elif pid:
            print("index-watch: running pid %s" % pid)
            return
        generation = os.urandom(16).hex()
        p = subprocess.Popen([sys.executable, "-I", SCRIPT, "run", "--every", str(a.every), "--generation", generation],
                             cwd=ROOT, env=dict(_providers().service_env(), SESSION_MASTER_PROJECT_DIR=ROOT),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **PC.detach_kwargs())
        rec = _record(p.pid, a.every, generation)
        end = time.monotonic() + 2.0
        # Linux shows an empty /proc/PID/cmdline for a moment after Popen returns (exec still running): retry, never accept less.
        while p.poll() is None and owner(rec) == "unknown" and time.monotonic() < end:
            time.sleep(0.01)
        if p.poll() is not None or owner(rec) != "alive":
            raise KitError("index-watch: child identity unconfirmed")
        write_state(rec)
        print("index-watch: started pid %d (every %s)" % (p.pid, PC.format_seconds(a.every)))


def _stop(rec, restart):
    """Keep the operator's intent and identity until the target has exited."""
    state, pid = owner(rec), rec.get("pid")
    if state == "unknown":
        raise KitError("index-watch: ownership unconfirmed for pid %s" % pid)
    rec.update(stopped=not restart)
    if state == "alive":
        rec["stopping"] = True
        write_state(rec)

        def owned(target):
            """Check both the registry generation and fresh OS evidence before each signal."""
            return target == pid and read_state() == rec and owner(rec) == "alive"

        if not PC.stop_process_wait(pid, still_owned=owned, group=bool(rec.get("detached"))) or read_state() != rec:
            raise KitError("index-watch: exit unconfirmed for pid %s" % pid)
    rec.pop("stopping", None)
    rec["pid"] = None
    write_state(rec)
    print("index-watch: stopped pid %s" % pid if state == "alive" else "index-watch: not running")


def cmd_stop(a):
    """Serialize stop with starts, child publication and maintenance."""
    with PC.state_files().locked(STATE):
        _stop(read_state(), a.restart)


def cmd_status(a):
    """Print pid, interval, age of the last round, its duration and the last error."""
    rec = read_state()
    pid = running(rec)
    if not pid:
        print("index-watch: not running")
        return
    lr = rec.get("last_round")
    age = "%s ago" % PC.format_seconds(time.time() - lr) if lr else "none yet"
    print("index-watch: running pid %s, every %s, last round %s (%s ms)%s" % (
        pid, PC.format_seconds(rec["every"]) if rec.get("every") is not None else "unknown", age, rec.get("last_ms"), ", last error: " + rec["last_error"] if rec.get("last_error") else ""))


def main():
    """Command-line entry: start, stop, status, run."""
    ap = argparse.ArgumentParser(description="Background re-index of code-search and doc-search.")
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name, f in (("start", cmd_start), ("run", cmd_run)):
        p = sp.add_parser(name)
        p.add_argument("--every", type=int, default=DEFAULT_EVERY)
        if name == "run":
            p.add_argument("--generation", help=argparse.SUPPRESS)
        else:
            p.add_argument("--automatic", action="store_true", help=argparse.SUPPRESS)
            p.add_argument("--replace-generation", help=argparse.SUPPRESS)
        p.set_defaults(f=f)
    p = sp.add_parser("stop")
    p.add_argument("--restart", action="store_true", help="a start follows: the maintenance may start the watcher again")
    p.set_defaults(f=cmd_stop)
    sp.add_parser("status").set_defaults(f=cmd_status)
    a = ap.parse_args()
    try:
        a.f(a)
    except OSError as ex:
        raise KitError("index-watch: " + str(ex)) from ex


if __name__ == "__main__":
    main()
