"""Fake `claude -p` for check_multi_repo.py: acts like an agent of one project and records what that project lets it see.

It waits until the agent of the other project has started, so both run at the same time, then runs the shared kit's rules, code and
doc search, a file claim and the PreToolUse hook from its own working folder, and prints a provider result document."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

work = Path(os.environ["SMK_AGENT_WORK"])
kit = Path(os.environ["FAKE_KIT"])
sync = Path(os.environ["FAKE_SYNC"])
key = os.environ.get("SESSION_MASTER_PROJECT_ID", "")
other = os.environ["FAKE_OTHER"]
env = dict(os.environ, SESSION_MASTER_PID=str(os.getpid()))


def run(script, *args, stdin=None):
	"""Run a script of the shared kit from the agent's working folder; return its exit code and output."""
	r = subprocess.run([sys.executable, "-I", str(kit / script), *args], env=env, input=stdin, capture_output=True, text=True, timeout=120)
	return [r.returncode, r.stdout + r.stderr]


def wait_for(name):
	"""Wait up to two minutes for the other agent's marker NAME."""
	deadline = time.monotonic() + 120
	while not (sync / name).exists():
		if time.monotonic() > deadline:
			raise SystemExit("the other agent did not reach " + name)
		time.sleep(0.05)


(sync / (key + ".started")).write_text(str(os.getpid()))
wait_for(other + ".started")
seen = {"cwd": os.getcwd(), "key": key, "prompt": (work / "prompt.md").read_text(encoding="utf-8"),
        "rules": run("master.py", "rules"), "alpha_only": run("code-search.py", "def", "alpha_only"),
        "beta_only": run("code-search.py", "def", "beta_only"), "docs": run("doc-search.py", "q", "frobnicate"),
        "lock": run("master.py", "lock-files", os.environ["FAKE_JOB"], "src/shared.py")}
for name, target in (("own_write", os.getcwd()), ("foreign_write", os.environ["FAKE_OTHER_FOLDER"])):
	payload = {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": os.getcwd(),
	           "tool_input": {"file_path": os.path.join(target, "src", "shared.py"), "content": "x"}}
	seen[name] = run("master.py", "hook", stdin=json.dumps(payload))
(sync / (key + ".locked")).write_text("1")
wait_for(other + ".locked")
seen["locks"] = run("master.py", "file-locks")
(work / "seen.json").write_text(json.dumps(seen), encoding="utf-8")
(sync / (key + ".done")).write_text("1")
wait_for(other + ".done")	# keep the claim alive until the other agent has read the table
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "report of " + key,
                  "session_id": os.environ["FAKE_SESSION_" + key.upper()],
                  "usage": {"input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1},
                  "modelUsage": {"claude-sonnet-5-5": {}}}))
