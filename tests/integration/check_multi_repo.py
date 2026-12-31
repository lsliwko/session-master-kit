"""Two agents of two registered repositories run at the same time through `agent-run` with a fake `claude`; neither sees the other."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "default"))
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("multi_repo_fixture", HERE.parent / "default" / "test-kit-multi-repo.py")
FIXTURE = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(FIXTURE)
sys.path.pop(0)


def check_parallel_agents():
	"""Start one agent per repository in parallel and compare what each one saw."""
	with tempfile.TemporaryDirectory() as folder:
		root = Path(folder).resolve()
		home, state, user, sync, bin_dir = (root / n for n in ("home", "state", "user", "sync", "bin"))
		for path in (home, state, user, sync, bin_dir):
			path.mkdir()
		alpha, beta = FIXTURE.make_repos(root)
		kit = home / "session-master-kit"
		shutil.copytree(FIXTURE.KIT, kit, ignore=FIXTURE.SKIP)
		FIXTURE.write(home / "docs" / "hard-rules.md", "# Home rules\n\n1. HOME RULE: home only.\n")
		FIXTURE.write(kit / "session-master-config.json", json.dumps(dict(FIXTURE.registry_config(alpha, beta), task_loop={"wake_batch_seconds": 0})))
		before = {repo: FIXTURE.tree(repo) for repo in (alpha, beta)}
		fake = bin_dir / "claude"
		fake.write_text("#!%s\n" % sys.executable + (HERE / "multi_repo_fake_agent.py").read_text(encoding="utf-8"), encoding="utf-8")
		fake.chmod(0o755)
		(bin_dir / "claude.cmd").write_text('@"%s" -I "%%~dp0claude" %%*\r\n' % sys.executable, encoding="utf-8")
		env = {k: v for k, v in os.environ.items() if not any(
			part in k for part in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SESSION_ID", "SMK_", "CLAUDE", "FAKE_"))}
		env.update(HOME=str(user), USERPROFILE=str(user), SESSION_MASTER_DIR=str(state), SESSION_MASTER_PID=str(os.getpid()),
		           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1",
		           SESSION_MASTER_SERVER="off", CLAUDE_CODE_OAUTH_TOKEN="subscription", FAKE_KIT=str(kit), FAKE_SYNC=str(sync),
		           FAKE_SESSION_ALPHA="0211a7af-e029-41ed-9da0-61a4cbf524e1", FAKE_SESSION_BETA="0211a7af-e029-41ed-9da0-61a4cbf524e2",
		           PATH=str(bin_dir) + os.pathsep + str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""))

		def run(script, *args):
			"""Run a kit script at home and require success."""
			r = subprocess.run([sys.executable, "-I", str(kit / script), *args], cwd=str(home), env=env, capture_output=True, text=True,
			                   timeout=600)
			assert r.returncode == 0, (script, args, r.stdout, r.stderr)
			return r.stdout

		run("master.py", "claim", "fixture")
		for repo in ("alpha", "beta"):
			run("master.py", "t-add", "--project", repo, "--title", repo + " job", "Change " + repo)
		for tool in ("code-search.py", "doc-search.py"):
			run(tool, "index", "--project", "all")
		jobs = {"alpha": ("t1-ajob", "1", beta), "beta": ("t2-bjob", "2", alpha)}
		agents, status = {}, {"alpha": alpha / "docs" / "agent-status", "beta": beta / "handbook" / "agent-status"}
		for key, (job, task, _) in jobs.items():
			run("master.py", "brief", job.split("-", 1)[1], "--task", task, "--provider", "claude", "--kind", "code")
			with open(status[key] / "briefs" / (job + ".md"), "a", encoding="utf-8") as brief:	# an agent writes only the files its task names
				brief.write("\nFile to change: `%s`\n" % ((alpha if key == "alpha" else beta) / "src" / "shared.py"))
		for key, (job, task, other) in jobs.items():
			own = dict(env, FAKE_JOB=job, FAKE_OTHER="beta" if key == "alpha" else "alpha", FAKE_OTHER_FOLDER=str(other))
			agents[key] = subprocess.Popen([sys.executable, "-I", str(kit / "master.py"), "agent-run", job, str(status[key] / "briefs" / (job + ".md")),
			                                "--provider", "claude", "--task", task, "--kind", "code"], cwd=str(home), env=own,
			                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
		results = {}
		for key, proc in agents.items():
			try:
				out, err = proc.communicate(timeout=1500)
			except subprocess.TimeoutExpired:
				for p in agents.values():
					p.kill()
				return "FAIL", "agent-run of %s timed out" % key
			results[key] = (proc.returncode, out, err)
		for key, (code, out, err) in results.items():
			if code:
				return "FAIL", "agent-run %s exit %s: %s %s" % (key, code, out[-400:], err[-400:])
		for key, folder, mark, foreign in (("alpha", alpha, "ALPHA", "BETA"), ("beta", beta, "BETA", "ALPHA")):
			job = jobs[key][0]
			seen = json.loads((folder / ".smk" / "agents" / job / "seen.json").read_text(encoding="utf-8"))
			rules_file = str(alpha / "docs" / "hard-rules.md") if key == "alpha" else str(beta / "RULES.md")
			checks = {
				"working folder": Path(seen["cwd"]).resolve() == folder,
				"project variable": seen["key"] == key,
				"brief names own rules": rules_file in seen["prompt"] and str(jobs[key][2]) not in seen["prompt"],
				"own rules only": mark + " RULE" in seen["rules"][1] and foreign + " RULE" not in seen["rules"][1] and "HOME RULE" not in seen["rules"][1],
				"own symbol found": "%s_only()" % key in seen[key + "_only"][1],
				"foreign symbol hidden": "_only()" not in seen[("beta" if key == "alpha" else "alpha") + "_only"][1],
				"own docs only": mark + "_ONLY" in seen["docs"][1] and foreign + "_ONLY" not in seen["docs"][1],
				"claim of the same file name": seen["lock"][0] == 0,
				"own write allowed": seen["own_write"][0] == 0 and "BLOCKED" not in seen["own_write"][1],
				"foreign write refused": seen["foreign_write"][0] == 2 and "outside the work folder" in seen["foreign_write"][1],
				"both claims held at once": str(alpha / "src" / "shared.py") in seen["locks"][1] and str(beta / "src" / "shared.py") in seen["locks"][1],
			}
			failed = [name for name, passed in checks.items() if not passed]
			if failed:
				return "FAIL", "%s: %s; seen %s" % (key, ", ".join(failed), json.dumps(seen)[:1500])
		for repo, files in before.items():
			own = repo / ".smk" / ".gitignore"	# the kit's indexes and temporary files, hidden from git by their own .gitignore
			if own.parent.exists() and "*" not in own.read_text(encoding="utf-8").split():
				return "FAIL", ".smk of %s is not hidden from git" % repo.name
			if {n: t for n, t in FIXTURE.tree(repo).items() if "agent-status/" not in n and not (n in (".smk", ".smk/.gitignore", ".smk/db", ".smk/tmp", ".smk/agents") or n.startswith((".smk/db/", ".smk/tmp/", ".smk/agents/")))} != files:
				return "FAIL", "files changed in " + repo.name
	return "PASS", "two agent-run jobs in parallel, 11 isolation checks each, both repositories unchanged except their status folders"


CHECKS = [("multi-repo-parallel-agents", check_parallel_agents)]
