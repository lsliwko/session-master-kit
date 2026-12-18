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
		           MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", MASTER_NO_BUILD_CHECK="1")

		def run(tool, *args, cwd=home, options=None):
			"""Use only the copied kit and synthetic fixture directories."""
			r = subprocess.run([sys.executable, "-I", str(kit / (tool + ".py")), *args], cwd=cwd, env=env,
			                   input=json.dumps(options), text=True, capture_output=True, timeout=15)
			assert not r.returncode, (tool, args, r.stdout, r.stderr)
			return r.stdout

		registry = json.loads(run("master", "projects"))
		assert set(registry) == {"home", "extra"} and registry["home"]["name"] == "Fixture Home", registry
		run("master", "claim", "fixture")
		run("master", "t-add", "--project", "extra", "--title", "title", "details")
		run("master", "brief", "work", "--task", "1")
		assert str(code / "rules.md") in next((kit / "briefs").glob("*.md")).read_text()
		run("master", "post", "--from", "test", "--project", "extra", "item")
		assert json.loads((state / "master-inbox.jsonl").read_text().splitlines()[-1])["project_id"] == "extra"
		for tool, kind, op, query in (("code-search", "code", "def", "shared_symbol"), ("doc-search", "docs", "q", "SharedWord")):
			run(tool, "index", "--project", "all")
			assert "[extra]" in run(tool, op, query, cwd=code)
			out = run(tool, op, query, "--project", "all")
			assert "[home]" in out and "[extra]" in out, out
			result = json.loads(run("dashboard_index", kind, "query", options={"params": {"q": query, "op": op}, "project": "all"}))
			assert [p["project_id"] for p in result["projects"]] == ["home", "extra"], result
			assert all(p["count"] for p in result["projects"]), result
			if kind == "docs":
				assert "First" not in result["projects"][1]["text"] and "Second" not in result["projects"][0]["text"]
				both = json.loads(run("dashboard_index", kind, "query", options={"params": {"op": "tool", "q": "Catalog"}, "project": "all"}))
				first, second = (r["text"] for r in both["projects"])
				assert "First" in first and "Second" not in first and "Second" in second and "First" not in second, both
		assert sorted(str(p.relative_to(code).as_posix()) for p in code.rglob("*")) == ["docs", "docs/guide.md", "src", "src/sample.py"]
		run("master", "t-add", "--title", "Home task", "details")
		run("master", "q-add", "--title", "Home question", "details")
		run("kit_cli", "tasks-add", "--dir", str(home), "--title", "Script task")
		env["MASTER_TASK_PROJECT"] = "Explicit label"
		run("master", "t-add", "--title", "Override task", "details")
		run("master", "q-add", "--title", "Override question", "details")
		del env["MASTER_TASK_PROJECT"]
		config_path.write_text(json.dumps({"project_name": "Fixture Home"}))
		run("master", "t-add", "--title", "Standalone task", "details")
		run("master", "q-add", "--title", "Standalone question", "details")
		snap = json.loads(run("dashboard", "--json"))
		assert snap["project"] == "Fixture Home", snap["project"]
		tasks = {row["title"]: row["project"] for row in snap["tasks_detail"]}
		questions = {row["title"]: row["project"] for row in snap["questions_detail"]}
		assert [tasks[name] for name in ("Home task", "Script task", "Override task", "Standalone task")] == [
			"Fixture Home", "Fixture Home", "Explicit label", "Fixture Home"], tasks
		assert [questions[name] for name in ("Home question", "Override question", "Standalone question")] == [
			"Fixture Home", "Explicit label", "Fixture Home"], questions
		config_path.write_text(json.dumps({"project_name": "extra", "projects": config["projects"]}))
		run("master", "t-add", "--title", "Named home", "details")
		run("master", "t-add", "--project", "extra", "--title", "Registered target", "details")
		snap = json.loads(run("dashboard", "--json"))
		tasks = {row["title"]: (row["project"], row["project_id"]) for row in snap["tasks_detail"]}
		assert tasks["Named home"] == ("extra", "home") and tasks["Registered target"] == ("extra", "extra"), tasks
		config_path.write_text("{}")
		run("master", "t-add", "--title", "Unnamed home", "details")
		snap = json.loads(run("dashboard", "--json"))
		assert snap["project"] == "local"
		assert any(row["title"] == "Unnamed home" and row["project"] == "local" for row in snap["tasks_detail"])
	return "PASS", "two roots, four indexes, home name with and without a registry, and task/question defaults"


CHECKS = [("project-registry", check_projects)]
