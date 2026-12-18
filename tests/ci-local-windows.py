#!/usr/bin/env python3
"""Run the CI windows job locally in a Windows machine (VM) that shares a folder with this host.

The steps are parsed from .github/workflows/tests.yml (job `windows`), so the list cannot drift from CI.
Usage: python3 -I tests/ci-local-windows.py --share HOST_DIR --win-share WINDOWS_PATH --start 'CMD {bat}' [--clone DIR]
       [--timeout SECONDS] [--dry-run]
  --share      host folder the Windows side sees (the kit copy, the .bat and the log are written here)
  --win-share  the same folder as Windows sees it (for example \\\\host\\share\\dir)
  --start      host command that starts a .bat of the share on the Windows side; {bat} = the .bat file name
  --dry-run    only print the steps and write the .bat
Output: one `PASS|FAIL|INFO-FAIL name` line per step; exit 1 on any FAIL (steps with continue-on-error are informational)."""
import argparse, os, re, shlex, shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def windows_steps(text):
    """Return [(name, [commands], informational)] of the `windows` job's test steps in the workflow text."""
    m = re.search(r"(?ms)^  windows:\n(.*?)(?=^  \w[\w-]*:\n|\Z)", text)
    block = m.group(1) if m else ""
    steps = []
    for chunk in re.split(r"(?m)^      - ", block)[1:]:
        name = re.match(r"name: (.*)", chunk)
        run = re.search(r"(?ms)^        run: (\|\n)?(.*)", chunk)
        if not name or not run:
            continue
        lines = run.group(2).split("\n") if run.group(1) else [run.group(2).split("\n")[0]]
        cmds = []
        for ln in lines:
            ln = ln.strip()
            if ln.startswith(("python", "tests.bat ")):
                cmds.append(re.sub(r"\s+2>&1\s*\|.*$", "", ln))
        if cmds:
            steps.append((name.group(1).strip(), cmds, "continue-on-error: true" in chunk))
    return steps


def build_bat(steps, src, log, step_timeout=600):
    """Return the .bat text: copy the kit to a local temp folder, run each command, log `RESULT i code`."""
    out = ["@echo off", "setlocal", "set PYTHONUTF8=1", 'set "W=%TEMP%\\smk-ci"', 'rmdir /s /q "%W%" 2>nul',
           'xcopy /E /H /I /Q /Y "%s" "%%W%%" >nul' % src, 'cd /d "%W%"']
    i = 0
    for name, cmds, _ in steps:
        for c in cmds:
            i += 1
            label = "STEP %d %s" % (i, name.replace(">", " ").replace("|", " "))
            out.append("echo %s" % label)
            out.append("echo %s >> \"%s\"" % (label, log))
            out.append("python tests/ci-step.py %d %s >> \"%s\" 2>&1" % (step_timeout, c, log))
            out.append("echo RESULT %d %%errorlevel%%" % i)
            out.append("echo RESULT %d %%errorlevel%% >> \"%s\"" % (i, log))
    out.append('echo DONE >> "%s"' % log)
    return "\r\n".join(out) + "\r\n"


def new_text(path, offset):
    """Return (text appended to the file since offset, new offset); bytes are read so the offset stays exact."""
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    return data.decode("utf-8", "replace"), offset + len(data)


def main():
    """Parse arguments, copy the clone, start the .bat, wait for DONE, print the verdict."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--share", required=True)
    ap.add_argument("--win-share", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--clone", default=str(ROOT))
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--step-timeout", type=int, default=600, help="seconds per command; a hung command is killed (exit 124)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    clone, share = Path(a.clone), Path(a.share)
    steps = windows_steps((clone / ".github/workflows/tests.yml").read_text(encoding="utf-8"))
    if not steps:
        print("FAIL no windows steps found in tests.yml")
        return 1
    ws = a.win_share.rstrip("\\")
    work = share / "kit-ci"
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(clone, work / "kit", ignore=shutil.ignore_patterns(".git", "__pycache__", ".cache"))
    log = share / "kit-ci.log"
    log.write_text("")
    bat = work / "kit-ci.bat"
    with bat.open("w", newline="") as stream:
        stream.write(build_bat(steps, ws + "\\kit-ci\\kit", ws + "\\kit-ci.log", a.step_timeout))
    shutil.copy(bat, share / "kit-ci.bat")
    n = sum(len(c) for _, c, _ in steps)
    print("steps: %d (%d commands)" % (len(steps), n))
    if a.dry_run:
        print(bat.read_text())
        return 0
    subprocess.run(a.start.replace("{bat}", "kit-ci.bat"), shell=True, check=True)
    end = time.time() + a.timeout
    offset, seen = 0, ""
    while time.time() < end and "\nDONE" not in "\n" + seen:
        chunk, offset = new_text(log, offset)
        if chunk:
            print(chunk, end="", flush=True)
            seen += chunk
        else:
            time.sleep(2)
    chunk, offset = new_text(log, offset)
    print(chunk, end="", flush=True)
    text = log.read_text(errors="replace")
    if "\nDONE" not in "\n" + text:
        print("FAIL timeout after %d s (log %s)" % (a.timeout, log))
        return 1
    res = dict((int(i), int(c)) for i, c in re.findall(r"(?m)^RESULT (\d+) (-?\d+)", text))
    bad, i = 0, 0
    for name, cmds, info in steps:
        for c in cmds:
            i += 1
            ok = res.get(i) == 0
            bad += 0 if ok or info else 1
            print("%s %s: %s" % ("PASS" if ok else ("INFO-FAIL" if info else "FAIL"), name, c))
    print("WINDOWS CI: %s (log %s)" % ("PASS" if not bad else "FAIL %d" % bad, log))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
