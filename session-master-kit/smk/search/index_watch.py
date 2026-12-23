#!/usr/bin/env python3
"""index-watch: background re-index of the code and docs search indexes every N seconds (default 10).

  index-watch.py start [--every 10]   start the watcher (detached, nice 19); no-op when one already runs
  index-watch.py stop [--restart]     stop it and record that this was on purpose (--restart: a start follows); it also stops
                                      by itself when its pid in the state file is removed or replaced
  index-watch.py status               running pid, interval, last round, last error
  index-watch.py run [--every 10]     the loop itself, in the foreground (what `start` launches)

Each round runs `code-search.py index --quick` and `doc-search.py index --quick` (a file whose size, times and file id are
those of its last read is not opened; every file is read again every 10 minutes) with SMK_SEARCH_NO_METRICS=1, so the rounds write no rows to sqlite-metrics.jsonl (the metrics show queries only).
With a configured "projects" registry a round indexes home and every registered project, one command per project and index,
each into its own index folder (one `batch` process does them all; what it could not index runs again as its own command, which
reports the error). The registry is read again every round, so an added or removed project needs no restart. A
failing project or a missing or unreadable project folder (its index is kept) does not stop the others; `status` shows each
project, and an index built from another folder than its key points to now (it is rebuilt by itself, see moved.py).
A round that is still busy delays the next one; rounds never overlap. Queries keep their own fallback (a quiet index first when
the last one is older than 15 s) for the time the watcher is not running.
The example plugin examples/plugins/rag_index.py starts it on claim, session start and every prompt.
Project: $SESSION_MASTER_PROJECT_DIR (or a provider's *_PROJECT_DIR), else the folder above `session-master-kit/`, else the cwd.
State: <state dir>/rag-index-watch.json (pid, every, started, last round, last error, mono = monotonic clock at the last round,
stopped = true after `stop`); log <state dir>/rag-index-watch.log
(errors only, trimmed to 200 lines). Run with `python3 -I`.
"""
import argparse
import contextlib
import importlib.util
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time

from smk.base.errors import KitError
from smk.session import identity
from smk.search import moved, paths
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


BATCH_SECONDS = 600  # the longest wait for one project of the batch child


def _read_lines(stream, lines):
    """Hand every line of STREAM to LINES; the reader closes it, since a close from another thread waits for the read."""
    with stream:
        for line in stream:
            lines.put(line)


class _Batch:
    """One child that indexes the projects KEYS in order and names, per project, the indexes it brought up to date.

    A child that dies or hangs names nothing more: the round then runs the remaining commands one by one."""

    def __init__(self, keys, env):
        self.child = None
        if keys and not env.get("SESSION_MASTER_SEARCH_COPY"):
            with contextlib.suppress(OSError):
                self.child = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "index-watch.py"), "batch", *keys], cwd=ROOT, env=env,
                                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **PC.text_kwargs())
        if self.child:
            self.lines = queue.Queue()
            self.reader = threading.Thread(target=_read_lines, args=(self.child.stdout, self.lines), daemon=True)
            self.reader.start()

    def next(self, key):
        """The scripts that succeeded for KEY. Never waits for the end of the pipe: what the child started may still hold it."""
        if not self.child:
            return []
        end = time.monotonic() + BATCH_SECONDS
        gone = False
        while True:
            try:
                words = self.lines.get(timeout=0.2).split()
            except queue.Empty:
                if gone or time.monotonic() >= end:
                    break
                gone = self.child.poll() is not None  # one more wait for what it wrote before it ended
                continue
            if words[:2] == ["done", key]:
                return words[2:]
        self.child.kill()
        return []

    def close(self):
        """End the child, also when the round was stopped before its last project."""
        if self.child:
            self.child.kill()
            self.child.wait()
            self.reader.join(1)


def cmd_batch(a):
    """The child of _Batch: a fresh copy of each search module per project, since a module binds its project when it loads."""
    out = sys.stdout
    for key in a.keys:
        os.environ["SESSION_MASTER_PROJECT_ID"] = key
        ok = []
        for script in SCRIPTS:
            name = script[:-3].replace("-", "_")
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    spec = _KL.spec("batch_%s_%s" % (name, key), os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py"))
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    module.cmd_index(module.parse_args(["index", "--quick"]), quiet=True)
                ok.append(script)
            except (Exception, SystemExit):
                pass
        print("done", key, *ok, file=out, flush=True)


def one_round(stop, done=None):
    """Index home, or every registered project; returns the error text, or "" when all succeeded.

    DONE(key, error, ms) is called after each registered project; it may fill STOP to end the round there."""
    env = dict(os.environ, SMK_SEARCH_NO_METRICS="1", SESSION_MASTER_PROJECT_DIR=ROOT)
    try:
        registry = _providers().project_registry(HERE)
    except Exception as e:
        return "project registry: %s" % e
    errs = []
    batch = _Batch([k for k in registry.rows if os.path.isdir(registry.folder(k))] if registry and not stop else [], env)
    for key in list(registry.rows) if registry else [None]:
        if stop:
            break
        t0, mine = time.time(), []
        if key and not os.path.isdir(registry.folder(key)):
            mine.append("project folder missing")  # indexing it would empty its index
        else:
            ready = batch.next(key) if key else []
            for s in SCRIPTS:
                if stop:
                    break
                if s in ready:
                    continue
                try:
                    r = subprocess.run([sys.executable, "-I", os.path.join(HERE, s), "index", "--quick", *(["--project", key] if key else [])],
                                       cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600, **PC.text_kwargs())
                    if r.returncode:
                        mine.append("%s exit %d: %s" % (s, r.returncode, (r.stderr or "").strip()[-300:]))
                except Exception as e:
                    mine.append("%s: %s" % (s, PC.subprocess_error(e)))
        if not key:
            errs += mine
            continue
        if mine:
            errs.append("%s: %s" % (key, "; ".join(mine)))
        if done and not stop:
            done(key, "; ".join(mine), int((time.time() - t0) * 1000))
    batch.close()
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

    projects = {}

    def done(key, error, ms):
        """A long round over many projects stays visibly alive, and ends early once stopped or replaced."""
        projects[key] = {"error": error, "ms": ms}
        publish(mono=time.monotonic())
        if not current():
            stop.append(1)

    while not stop and current():
        t0 = time.time()
        projects.clear()
        err = one_round(stop, done)
        if err:
            log_error(err)
        rec.pop("projects", None)
        if projects:
            rec["projects"] = dict(projects)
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


def folder_notes():
    """T1431: the indexes built from another folder than their key points to now, or rebuilt because of that."""
    try:
        registry = _providers().project_registry(HERE)
        for key in registry.rows if registry else ():
            root = registry.folder(key)
            for kind, db in paths.indexes(root, registry.search_config(key), registry.rag, registry, key).items():
                note = moved.note(db, root)
                if note:
                    print("  %s %s index: %s" % (key, kind, note))
    except Exception as e:
        print("  project registry: %s" % e)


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
    for key, row in (rec.get("projects") or {}).items():
        print("  %s: %s (%s ms)" % (key, " ".join(row["error"].split()) if row["error"] else "ok", row["ms"]))
    folder_notes()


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
    p = sp.add_parser("batch")
    p.add_argument("keys", nargs="+")
    p.set_defaults(f=cmd_batch)
    a = ap.parse_args()
    try:
        a.f(a)
    except OSError as ex:
        raise KitError("index-watch: " + str(ex)) from ex


if __name__ == "__main__":
    main()
