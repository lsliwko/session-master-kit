"""Exercise the CLI and index workers in an isolated multi-project fixture."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def check_projects():
	"""Index the same file names twice and verify ownership and read-only source folders."""
	with tempfile.TemporaryDirectory() as folder:
		base = Path(folder).resolve()
		home, state, code = base / "local", base / "state", base / "source"
		kit = home / "session-master-kit"
		shutil.copytree(Path(__file__).resolve().parents[2] / kit.name, kit,
		                ignore=shutil.ignore_patterns("session-master*.json", "plugins", "briefs", "__pycache__"))
		for root, text in ((home, "First"), (code, "Second")):
			(root / "docs").mkdir(parents=True)
			(root / "docs" / "guide.md").write_text("# Heading\n\nSharedWord " + text + "\n")
			(root / "src").mkdir()
			(root / "src" / "sample.py").write_text("# Catalog " + text + "\ndef shared_symbol():\n    return '" + text + "'\n")
		config = {"project_name": "Fixture Home", "projects": {"extra": {"folder": str(code), "rules": ["rules.md"]}}, "code_search": {"roots": ["src"]}}
		config["doc_search"] = {"catalog": {"tools": ["src/*.py"]}}
		config_path = kit / "session-master.json"
		config_path.write_text(json.dumps(config))
		env = {k: v for k, v in os.environ.items() if not any(x in k for x in ("MASTER", "PROJECT_DIR", "RAG_DIR", "CODE_SEARCH", "SMK_", "SESSION_ID"))}
		env.update(HOME=str(base), USERPROFILE=str(base), SESSION_MASTER_DIR=str(state), SESSION_MASTER_PID=str(os.getpid()),
		           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1",
		           SESSION_MASTER_SERVER="off")

		def run(tool, *args, cwd=home, options=None):
			"""Use only the copied kit and synthetic fixture directories."""
			r = subprocess.run([sys.executable, "-I", str(kit / (tool + ".py")), *args], cwd=cwd, env=env,
			                   input=json.dumps(options), text=True, capture_output=True, timeout=75)
			assert not r.returncode, (tool, args, r.stdout, r.stderr)
			return r.stdout

		registry = json.loads(run("master", "projects"))
		assert set(registry) == {"home", "extra"} and registry["home"]["name"] == "Fixture Home", registry
		run("master", "claim", "fixture")
		run("master", "t-add", "--project", "extra", "--title", "title", "details")
		run("master", "brief", "work", "--task", "1")
		assert str(code / "rules.md") in next((code / "docs" / "agent-status" / "briefs").glob("*.md")).read_text()
		run("master", "post", "--from", "test", "--project", "extra", "item")
		assert json.loads((state / "master-inbox.jsonl").read_text().splitlines()[-1])["project_id"] == "extra"
		for tool, kind, op, query in (("code-search", "code", "def", "shared_symbol"), ("doc-search", "docs", "q", "SharedWord")):
			run(tool, "index", "--project", "all")
			assert "[extra]" in run(tool, op, query, cwd=code)
			out = run(tool, op, query, "--project", "all")
			assert "[home]" in out and "[extra]" in out, out
		assert "*" in (code / ".smk" / ".gitignore").read_text(encoding="utf-8").split(), ".smk is not hidden from git"
		assert sorted(n for n in (p.relative_to(code).as_posix() for p in code.rglob("*")) if not n.startswith("docs/agent-status") and not (n in (".smk", ".smk/.gitignore", ".smk/db", ".smk/tmp", ".smk/agents", ".smk/agents/t1-work") or n.startswith((".smk/db/", ".smk/tmp/")))) == ["docs", "docs/guide.md", "src", "src/sample.py"]
		run("master", "t-add", "--title", "Home task", "details")
		run("master", "q-add", "--title", "Home question", "details")
		run("master", "t-add", "--title", "Script task", "details")
		env["MASTER_TASK_PROJECT"] = "Explicit label"	# with a project list an unknown label is refused
		refused = subprocess.run([sys.executable, "-I", str(kit / "master.py"), "t-add", "--title", "Refused task", "details"], cwd=home, env=env,
		                         text=True, capture_output=True, timeout=75)
		assert refused.returncode and "unknown project 'Explicit label'" in refused.stderr, (refused.returncode, refused.stderr)
		env["MASTER_TASK_PROJECT"] = "extra"
		run("master", "t-add", "--title", "Override task", "details")
		run("master", "q-add", "--title", "Override question", "details")
		del env["MASTER_TASK_PROJECT"]
		config_path.write_text(json.dumps({"project_name": "Fixture Home"}))
		run("master", "t-add", "--title", "Standalone task", "details")
		run("master", "q-add", "--title", "Standalone question", "details")
		snap = json.loads(run("dashboard", "--json"))
		assert snap["project"] == "Fixture Home", snap["project"]
		tasks = {row["title"]: row["project"] for row in snap["tasks_detail"]}
		assert "Refused task" not in tasks, tasks
		questions = {row["title"]: row["project"] for row in snap["questions_detail"]}
		assert [tasks[name] for name in ("Home task", "Script task", "Override task", "Standalone task")] == [
			"Fixture Home", "Fixture Home", "extra", "Fixture Home"], tasks
		assert [questions[name] for name in ("Home question", "Override question", "Standalone question")] == [
			"Fixture Home", "extra", "Fixture Home"], questions
		config_path.write_text(json.dumps({"project_name": "extra", "projects": config["projects"]}))
		run("master", "t-add", "--title", "Named home", "details")
		run("master", "t-add", "--project", "extra", "--title", "Registered target", "details")
		snap = json.loads(run("dashboard", "--json"))
		tasks = {row["title"]: (row["project"], row["project_id"]) for row in snap["tasks_detail"]}
		# "extra" is another project's key: it stays with that project, and the home of that name is listed as "home"
		assert tasks["Named home"] == ("home", "home") and tasks["Registered target"] == ("extra", "extra"), tasks
		config_path.write_text("{}")
		run("master", "t-add", "--title", "Unnamed home", "details")
		snap = json.loads(run("dashboard", "--json"))
		assert snap["project"] == "local"
		assert any(row["title"] == "Unnamed home" and row["project"] == "local" for row in snap["tasks_detail"])
	return "PASS", "two roots, four indexes, home name with and without a registry, and task/question defaults"


CHECKS = [("project-registry", check_projects)]
