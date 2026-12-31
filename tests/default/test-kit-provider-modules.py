#!/usr/bin/env python3
"""Offline contract test of the provider interface: providers/base.py, one providers/<id>.py per provider, the registry providers/__init__.py.

Checks: every provider has exactly the public member set of Provider (no extra public names in the files); the registry functions
and the unknown-provider fallback; a FAKE provider added to a temp kit copy (one file + one PROVIDERS entry) shows up in the
registry, the helper backends, the installer, the dashboard (labels, rules, catalog, API v2) and the quota pool without other
edits; no file outside providers/ holds a host's file format, endpoint or settings key, and no file outside platform_compat.py an
OS-specific call. With SMK_ORIG_KIT set to a kit folder from before the provider split, the shared tables and the helper CLI calls (fake CLIs
on PATH, never a real AI CLI) must give the same answers.

Usage: python3 -I tests/default/test-kit-provider-modules.py [REPO_ROOT]
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
# Variables a live host session sets: cleared so the kit copy never resolves the caller's project or session.
_ENV_DROP_PREFIXES = ("SESSION_MASTER_", "CLAUDE_", "CODEX_", "GEMINI_", "ANTIGRAVITY_", "CURSOR_", "WINDSURF_", "CLINE_",
                      "OPENCODE_", "AIDER_", "COPILOT_", "KIRO_", "KIMI_", "OLLAMA_", "MASTER_")

FAKE_PROVIDER = '''"""Test-only provider: a host named "fake"."""
from provider_base import Provider


class FakeProvider(Provider):
	"""A host that only exists in this test."""
	NAME = "fake"
	LABEL = "Fake Host"
	ALIASES = ("fake-alias",)
	BINS = ("fakecli",)
	MODEL_KEYWORDS = ("fakemodel",)
	KNOWN_MODELS = ("fakemodel-1",)
	CHART_LABEL = "Fake"
	DEFAULT_RULE = {"complexity": "low", "instructions": "Fake work."}
	SKILL_PATH = ".fake/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = "Fake Host CLI"
	HOOK_TEMPLATE_HOSTS = {"fakehost": "fake"}
	HELPER_CLI = {"bins": ("fakecli",), "model": "", "model_flag": ["-m"], "argv": ["run", "{prompt}"], "sub": 1}
	HELPER_PRIORITY = 99
	MODEL_WINDOWS = {"fakemodel": 64000}
	COMPACT_COMMAND = "/fake-compact"

	def detect_cmd(self, exe, script_args, script_stem):
		"""True for the fakecli executable."""
		return exe == "fakecli"


PROVIDER = FakeProvider()
'''


_load = tkit.load_path


def _clean_env(**extra):
	"""Return os.environ without host-session variables, plus EXTRA."""
	env = {k: v for k, v in os.environ.items() if not k.startswith(_ENV_DROP_PREFIXES)}
	env.update(extra)
	return env


P = _load("smk_provider_modules_test", tkit.kit_path("providers", folder=KIT))


def _base():
	"""Return the Provider base class the registry loaded."""
	return type(P.get_provider(P.DEFAULT_PROVIDER)).__mro__[-2]


def _public(obj):
	"""Return the public member names of OBJ."""
	return {n for n in dir(obj) if not n.startswith("_")}


def test_folder_layout():
	"""The package providers/ holds the registry (__init__.py), base.py and one file per registered id; no unregistered file and
	no top-level providers.py next to it."""
	files = {f[:-3] for f in os.listdir(P.PROVIDER_DIR) if f.endswith(".py")}
	assert os.path.abspath(P.__file__) == os.path.join(P.PROVIDER_DIR, "__init__.py")
	assert not os.path.exists(tkit.kit_path("providers.py", folder=KIT))
	assert {"base", "__init__"} <= files and files - {"base", "__init__"} == set(P.PROVIDERS), sorted(files ^ set(P.PROVIDERS))
	assert list(P.PROVIDER_INSTANCES) == list(P.PROVIDERS), "a registered provider file failed to load"


def test_same_interface_per_provider():
	"""Every provider object has exactly the public members of Provider; its class adds no public name of its own."""
	base = _base()
	expected = _public(base)
	for prov in P.iter_providers():
		assert _public(prov) == expected, (prov.NAME, sorted(_public(prov) ^ expected))
		extra = {n for n in vars(type(prov)) if not n.startswith("_")} - expected
		assert not extra, (prov.NAME, sorted(extra))
		assert prov.P is not None and prov.NAME


def test_provider_files_export_only_provider():
	"""A provider file's public module names are PROVIDER, its class, the imported Provider and imported modules."""
	base = sys.modules["smk_provider_base:" + os.path.dirname(P.PROVIDER_DIR)]
	for name in P.PROVIDERS:
		with mock.patch.dict(sys.modules, {"provider_base": base}):
			mod = _load("smk_provider_check_" + name, os.path.join(P.PROVIDER_DIR, name + ".py"))
		cls = type(mod.PROVIDER)
		for key, value in vars(mod).items():
			if key.startswith("_") or isinstance(value, types.ModuleType):
				continue
			assert key in ("PROVIDER", "Provider", cls.__name__), (name, key)


def test_registry_api():
	"""iter_providers/get_provider/provider_ids/canonical_provider/review_models answer from the provider objects."""
	ids = P.provider_ids()
	assert ids == list(P.PROVIDERS) and [p.NAME for p in P.iter_providers()] == ids
	assert P.DEFAULT_PROVIDER == P.PROVIDERS[0]
	assert P.get_provider(" %s " % ids[0].upper()) is P.get_provider(ids[0])
	assert P.provider_ids(enabled=[ids[1]]) == [ids[1]]
	for prov in P.iter_providers():
		assert P.canonical_provider(prov.NAME.upper()) == prov.NAME
		for alias in prov.ALIASES:
			assert P.canonical_provider(alias) == prov.NAME, (alias, prov.NAME)
	all_aliases = [a for p in P.iter_providers() for a in p.ALIASES]
	assert len(all_aliases) == len(set(all_aliases)) and not set(all_aliases) & set(ids)
	assert P.review_models() == frozenset(m for p in P.iter_providers() for m in p.REVIEW_MODELS)
	assert P.LOCAL_PROVIDERS == tuple(p.NAME for p in P.iter_providers() if p.LOCAL)


def test_unknown_provider_fallback():
	"""An id that is not registered gets the neutral answers, never an exception."""
	assert P.get_provider("no-such-host") is None and P.provider("no-such-host") is None
	assert P.canonical_provider(" No-Such-Host ") == "no-such-host"
	assert P.env_fork_ids("no-such-host") == (None, None)
	assert P.local_models("no-such-host") == ("unavailable", [])
	assert P.process_matches("no-such-host", "/usr/bin/no-such-host") is False
	assert P.protocol_has("no-such-proto", "precompact") is False
	assert P.known_models("no-such-host", {}) == []


def test_claude_host_details():
	"""Claude-only details live in providers/claude.py: process match and the Windows hook template."""
	claude = P.get_provider("claude")
	if claude is None:
		return
	if os.name != "nt":
		assert claude.matches_process("/usr/local/bin/claude --resume")
		assert claude.matches_process("node /opt/node_modules/@anthropic-ai/claude-code/cli.js")
		assert not claude.matches_process("node /opt/app/server.js")
	with mock.patch.object(P.PC, "is_windows", return_value=True):
		assert claude.hook_template("claude") == "claude.windows"
	with mock.patch.object(P.PC, "is_windows", return_value=False):
		assert claude.hook_template("claude") == "claude"


def test_quota_snapshot_contract():
	"""Provider.quota_snapshot reads QUOTA_CACHE: missing, fresh and reset-stale snapshots."""
	prov = next((p for p in P.iter_providers() if p.QUOTA_CACHE), None)
	if prov is None:
		return
	state = tempfile.mkdtemp(prefix="kitprovmod-")
	try:
		assert prov.quota_snapshot(state, {}, 1000.0) == (False, False, None)
		path = os.path.join(state, prov.QUOTA_CACHE[0])
		with open(path, "w", encoding="utf-8") as f:
			json.dump({"fetched_at": 990.0, "probe": {"remaining_pct": 42}, "reset_epochs": []}, f)
		assert prov.quota_snapshot(state, {}, 1000.0) == (True, True, 42)
		assert prov.quota_snapshot(state, {}, 2000.0) == (True, False, None)
		assert _base().quota_snapshot(P.get_provider(P.DEFAULT_PROVIDER), state, {}, 1000.0)[0] is bool(P.get_provider(P.DEFAULT_PROVIDER).QUOTA_CACHE)
	finally:
		shutil.rmtree(state, ignore_errors=True)


def test_live_models_shape():
	"""live_models answers None or (status, list) for every provider (no host CLI on PATH gives no exception)."""
	for prov in P.iter_providers():
		if prov.LOCAL:
			continue
		with mock.patch.object(shutil, "which", return_value=None):
			ans = prov.live_models(types.SimpleNamespace())
		assert ans is None or (ans[0] in ("available", "empty", "unavailable") and isinstance(ans[1], list)), (prov.NAME, ans)


# ---- boundaries: provider formats only in providers/, OS calls only in platform_compat.py ----

# Text in code that belongs to one host's files, protocol or server. Docstrings and comments are not looked at.
_PROVIDER_MARKERS = re.compile(
	r"/api/(?:chat|generate|tags|embed|embeddings)\b|:11434|isSidechain|isApiErrorMessage|<synthetic>|^subagents$|[/\\]subagents\b|"
	r"^agent-$|^rollout-|autoCompactWindow|modelSettings|cache_(?:read|creation)_input_tokens|cached_input_tokens|^tool_use(?:_id|_result)?$|"
	r"^(?:input|output)_text$|^(?:response_item|event_msg|token_count|function_call|function_call_output)$|hookSpecificOutput|permissionDecision|"
	r"rate_limit_info|usageMetadata|USER_INPUT|PLANNER_RESPONSE|prompt_eval_count|/\.(?:claude|codex|gemini)/(?:projects|sessions|brain)")
# (file, marker text) pairs that are no provider code, and the entry scripts only one host starts.
_HOST_SCRIPTS = ("statusline.py", "codex-patch-hook.py")
_MARKERS_ALLOWED = {
	("dashboard.py", "subagents"), ("dashboard_api_v2.py", "subagents"), ("smk/dashboard/api_panels.py", "subagents"), ("smk/dashboard/snapshot.py", "subagents"), ("smk/dashboard/snapshot_parts.py", "subagents"),	# key of the dashboard's own JSON
	("smk/usage/session_stats.py", "cache_read_input_tokens"), ("smk/usage/session_stats.py", "cache_creation_input_tokens"),	# names of its own counters
	("smk/search/helper_llm.py", "/api/tags"),	# text printed by `helper status`
}
_OS_MODULES = ("ctypes", "fcntl", "msvcrt", "platform", "pwd", "grp", "resource", "termios", "winreg")
_OS_CALLS = {"sys.platform", "sys.getwindowsversion", "os.name", "os.uname", "os.kill", "os.killpg", "os.setsid", "os.getpgid", "os.nice",
             "os.link", "os.replace", "os.startfile", "os.getloadavg", "os.sysconf", "os.O_BINARY"}
_OS_KEYWORDS = ("creationflags", "start_new_session", "preexec_fn", "startupinfo")
_OS_ALLOWED = {("kit_loader.py", "os.name"), ("kit_loader.py", "sys.platform"),	# it runs before any kit module can be loaded, platform_compat.py included
               ("smk/base/sandbox.py", "os.name")}	# the test guard, loaded by its path before any kit module


MASTER_RELS = {os.path.relpath(p, KIT).replace(os.sep, "/") for p in tkit.master_files(folder=KIT)}	# the files of the module `master`


def _kit_sources(skip):
	"""Yield (name relative to its folder, syntax tree) of the kit modules and example plugins, without the relative paths SKIP starts."""
	for folder in (KIT, os.path.join(ROOT, "examples", "plugins")):
		for base, dirs, files in os.walk(folder):
			dirs[:] = [d for d in dirs if d not in ("__pycache__", ".state")]
			for name in sorted(files):
				rel = os.path.relpath(os.path.join(base, name), folder).replace(os.sep, "/")
				if name.endswith(".py") and not rel.startswith(skip):
					with open(os.path.join(base, name), encoding="utf-8") as f:
						yield rel, ast.parse(f.read())


def _code_strings(tree):
	"""Yield (line, text) of the string constants of TREE that are no docstring or other bare string statement."""
	bare = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}
	for node in ast.walk(tree):
		if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in bare:
			yield node.lineno, node.value


def test_provider_formats_stay_in_provider_files():
	"""No file outside providers/ names an endpoint, transcript field, settings key or hook answer field of one host."""
	hits = []
	for rel, tree in _kit_sources(("providers/", "smk/providers/") + _HOST_SCRIPTS):
		for line, text in _code_strings(tree):
			hits += ["%s:%d %s" % (rel, line, m.group(0)) for m in _PROVIDER_MARKERS.finditer(text) if (rel, m.group(0)) not in _MARKERS_ALLOWED and not (m.group(0) == "autoCompactWindow" and rel in MASTER_RELS)]	# text printed by `context-tune --apply-claude`
	assert not hits, "%d marker(s) outside providers/: %s" % (len(hits), "; ".join(hits))


def test_os_calls_stay_in_platform_compat():
	"""No file but platform_compat.py and its companions platform_optimise.py and tree_changes.py asks for the OS, imports an OS-only module or uses a call that differs between systems."""
	hits = []
	for rel, tree in _kit_sources(("smk/base/platform_compat.py", "smk/base/platform_optimise.py", "smk/base/tree_changes.py", "smk/session/shared_queue.py", "smk/jobqueue/agent.py",
	                              "smk/jobqueue/sampler.py", "smk/jobqueue/agent_care.py")):	# the queue's three run alone on a remote machine
		for node in ast.walk(tree):
			found = []
			if isinstance(node, ast.Import):
				found = [a.name for a in node.names if a.name.split(".")[0] in _OS_MODULES]
			elif isinstance(node, ast.ImportFrom):
				found = [node.module] if (node.module or "").split(".")[0] in _OS_MODULES else []
			elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
				found = [n for n in ("%s.%s" % (node.value.id, node.attr),) if n in _OS_CALLS]
			elif isinstance(node, ast.keyword):
				found = [node.arg] if node.arg in _OS_KEYWORDS else []
			hits += ["%s:%d %s" % (rel, getattr(node, "lineno", 0) or getattr(getattr(node, "value", None), "lineno", 0), n) for n in found if (rel, n) not in _OS_ALLOWED]
	assert not hits, "%d OS call(s) outside platform_compat.py and its companions: %s" % (len(hits), "; ".join(hits))


# ---- fake provider in a temp kit copy (run in a child process with a clean environment) ----

def _fake_driver(kit):
	"""Child process: load the kit copy KIT with the fake provider and print what each consumer sees of it as JSON."""
	sys.path.insert(0, kit)
	out = {}
	reg = _load("fake_providers", os.path.join(kit, "providers", "__init__.py"))
	prov = reg.get_provider("fake")
	out["registry"] = {"ids": reg.provider_ids(), "label": prov.LABEL if prov else None, "alias": reg.canonical_provider("fake-alias"),
	                   "cmd": reg.process_matches("fake", "/opt/bin/fakecli --go"), "model": reg.infer_provider_from_model("fakemodel-1"),
	                   "known": reg.known_models("fake", {}), "meta": "fake" in reg.PROVIDER_METADATA}
	helper = _load("fake_helper", os.path.join(kit, "helper_llm.py"))
	out["helper"] = {"order": list(helper.BACKEND_ORDER), "cli": "fake" in helper.CLI_SPECS, "alias": helper.BACKEND_ALIASES.get("fake-alias")}
	inst = _load("fake_installer", os.path.join(kit, "installer.py"))
	out["installer"] = {"host": inst._HOOK_HOSTS.get("fakehost"), "skill": list(inst.PROVIDER_HANDOVER_SKILLS.get("fake") or ())}
	tuning = _load("fake_tuning", os.path.join(kit, "context_tuning.py"))
	out["tuning"] = {"window": tuning.default_model_windows().get("fakemodel"), "compact": tuning.compact_command("fake")}
	quota = _load("fake_quota", os.path.join(kit, "provider_quota.py"))
	state = tempfile.mkdtemp(prefix="kitprovmod-")
	out["quota"] = {"stats": "fake" in quota._collect_local_stats_usage(None),
	                "pool": sorted(quota.probe_all_providers(state_dir=state, config={}, providers=["fake", "no-such-host"]))}
	dash = _load("fake_dashboard", os.path.join(kit, "dashboard.py"))
	out["dashboard"] = {"label": dash._PROVIDER_LABELS.get("fake"), "rule": dash._DEFAULT_PROVIDER_RULES.get("fake")}
	orig = (dash.M.CONFIG, dash.M.STATE, dash.PQ, dash.MQ)
	try:
		dash.M.CONFIG, dash.M.STATE, dash.MQ = {}, state, None
		dash.PQ = mock.Mock(spec=["probe_all_providers", "resolve_thresholds"])
		dash.PQ.resolve_thresholds.return_value = {}
		dash.PQ.probe_all_providers.return_value = {}
		with mock.patch.object(dash.M, "read_lock", return_value={"provider": "fake"}), \
			mock.patch.object(dash.P.get_provider("gpt"), "_probe_codex_models", return_value=[]), \
			mock.patch.object(dash.P, "probe_ollama_models", return_value=("unavailable", [])), \
			mock.patch.object(dash, "_general_settings_path", return_value=os.path.join(state, "missing.json")), \
			mock.patch.object(dash, "_detect_provider_available", return_value=True):
			gs = dash._read_general_settings()
	finally:
		dash.M.CONFIG, dash.M.STATE, dash.PQ, dash.MQ = orig
	row = next((r for r in gs["providers_catalog"] if r.get("id") == "fake"), {})
	out["dashboard"].update(catalog=row.get("label"), models=row.get("models"))
	if os.path.isfile(os.path.join(kit, "dashboard_api_v2.py")):
		api = _load("fake_api_v2", os.path.join(kit, "dashboard_api_v2.py"))
		api.bind(vars(dash))
		out["dashboard"]["api_v2"] = "fake" in api.registered_providers()
	out["dashboard"]["chart"] = dash.P.get_provider("fake").CHART_LABEL
	shutil.rmtree(state, ignore_errors=True)
	print(json.dumps(out))


def test_fake_provider_needs_one_file_and_one_registration():
	"""A new providers/fake.py plus its id in PROVIDERS reaches every consumer of the registry."""
	tmp = tempfile.mkdtemp(prefix="kitprovmod-")
	try:
		proj = os.path.join(tmp, "proj")
		kit = tkit.copy_kit(os.path.join(proj, "session-master-kit"), KIT)
		with open(os.path.join(kit, "providers", "fake.py"), "w", encoding="utf-8") as f:
			f.write(FAKE_PROVIDER)
		path = os.path.join(kit, "smk", "providers", "registry.py")
		with open(path, encoding="utf-8") as f:
			src = f.read()
		last = '\t"%s",\n)' % P.PROVIDERS[-1]
		assert last in src
		with open(path, "w", encoding="utf-8") as f:
			f.write(src.replace(last, '\t"%s",\n\t"fake",\n)' % P.PROVIDERS[-1], 1))
		state = os.path.join(tmp, "state")
		os.makedirs(state)
		env = _clean_env(SESSION_MASTER_PROJECT_DIR=proj, SESSION_MASTER_DIR=state, SESSION_MASTER_HELPER_LLM="off", HOME=tmp)
		res = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), "--fake-driver", kit], cwd=proj, env=env,
		                     capture_output=True, text=True, timeout=600)
		assert res.returncode == 0, res.stderr[-3000:]
		out = json.loads(res.stdout.strip().splitlines()[-1])
	finally:
		shutil.rmtree(tmp, ignore_errors=True)
	r = out["registry"]
	assert r["ids"][-1] == "fake" and r["label"] == "Fake Host" and r["alias"] == "fake" and r["meta"], r
	assert r["cmd"] is True and r["model"] == "fake" and r["known"] == ["fakemodel-1"], r
	assert out["helper"]["order"][-1] == "fake" and out["helper"]["cli"] and out["helper"]["alias"] == "fake", out["helper"]
	assert out["installer"] == {"host": "fake", "skill": [".fake/skills/handover-session-master/SKILL.md", "Fake Host CLI"]}, out["installer"]
	assert out["tuning"] == {"window": 64000, "compact": "/fake-compact"}, out["tuning"]
	assert out["quota"] == {"stats": True, "pool": ["fake"]}, out["quota"]
	d = out["dashboard"]
	assert d["label"] == "Fake Host" and d["rule"] == {"complexity": "low", "instructions": "Fake work."}, d
	assert d["catalog"] and "fakemodel-1" in (d["models"] or []), d
	assert d.get("api_v2", True) is True, d
	assert d["chart"] == "Fake", d


# ---- equivalence with a kit from before the provider split (optional: SMK_ORIG_KIT) ----

_CMDS = ("/usr/local/bin/claude --resume", "node /opt/node_modules/@anthropic-ai/claude-code/cli.js", "/usr/bin/codex exec x",
         "/opt/homebrew/bin/gemini", "agy chat", "/usr/bin/cursor-agent", "opencode run", "aider --yes", "copilot", "kiro-cli chat",
         "q chat", "/usr/bin/ollama serve", "python3 server.py", "node /opt/app/server.js", "windsurf", "cline")
_MODELS = ("claude-opus-5-5", "gpt-5.4-codex", "o3", "gemini-4-neon-high", "llama3:8b", "qwen2.5-coder", "grok-code-fast-1",
           "kimi-k2:free", "deepseek-r1", "unknown-model")
_PAYLOADS = ({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}, "session_id": "s"},
             {"hookEventName": "PreToolUse", "toolName": "run_command", "toolInput": {"CommandLine": "ls"}},
             {"agent_action_name": "pre_run_command", "tool_info": {"command_line": "ls"}, "trajectory_id": "t"},
             {"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": "ls"}},
             {"event": "tool.execute.before", "tool": "bash", "args": {"command": "ls"}})


def _equivalence_driver(orig, kit, fakebin):
	"""Child process: print the answers of the old kit ORIG and the new kit KIT for the shared tables and helper CLI calls."""
	res = {}
	for tag, folder in (("orig", orig), ("new", kit)):
		pkg = os.path.join(folder, "providers", "__init__.py")	# a kit from before the split has one providers.py
		reg = _load("eq_providers_" + tag, pkg if os.path.isfile(pkg) else os.path.join(folder, "providers.py"))
		a = {"providers": list(reg.PROVIDERS), "local": list(reg.LOCAL_PROVIDERS),
		     "cmd": [reg.detect_provider_cmd(c) for c in _CMDS], "model": [reg.infer_provider_from_model(m) for m in _MODELS],
		     "proto": [reg.detect_hook_protocol(dict(p)) for p in _PAYLOADS],
		     "norm": [reg.normalize_hook_payload(dict(p)) for p in _PAYLOADS],
		     "tiers": reg.DEFAULT_MODEL_TIERS, "pricing": reg.DEFAULT_PRICING,
		     "known": {p: reg.known_models(p, {}) for p in reg.PROVIDERS}}
		helper = _load("eq_helper_" + tag, os.path.join(folder, "helper_llm.py"))
		a["helper_order"] = list(helper.BACKEND_ORDER)
		# where a program is searched is compared by the result (helper_paths), not by the form of the search list
		a["helper_specs"] = {h: {k: v for k, v in spec.items() if k not in ("bins", "dirs")} for h, spec in helper.CLI_SPECS.items()}
		a["helper_aliases"] = helper.BACKEND_ALIASES
		a["helper_paths"] = {n: helper.cli_path(n) for n in helper.CLI_SPECS}
		a["helper_chat"] = {}
		for n in helper.CLI_SPECS:
			try:
				a["helper_chat"][n] = helper.cli_chat(n, "say hi", model="m-1", timeout=20.0)
			except Exception as exc:
				a["helper_chat"][n] = "error: %s" % type(exc).__name__
		res[tag] = a
	print(json.dumps(res, default=str))


def test_equivalence_with_pre_split_kit():
	"""With SMK_ORIG_KIT, the new kit gives the old answers (helper aliases may only grow); fake CLIs echo their argv."""
	orig = os.environ.get("SMK_ORIG_KIT")
	if not orig or os.name == "nt":
		print("SKIP equivalence (set SMK_ORIG_KIT to a pre-split kit folder; POSIX only)")
		return
	tmp = tempfile.mkdtemp(prefix="kitprovmod-")
	try:
		fakebin = os.path.join(tmp, "bin")
		os.makedirs(fakebin)
		for name in ("claude", "gemini", "agy", "codex", "opencode", "aider", "copilot", "cursor-agent", "kiro-cli", "q", "ollama"):
			path = os.path.join(fakebin, name)
			with open(path, "w", encoding="utf-8") as f:
				f.write('#!/bin/sh\necho "%s $*"\n' % name)
			os.chmod(path, 0o755)
		env = _clean_env(PATH=fakebin + os.pathsep + "/usr/bin:/bin", HOME=tmp, SESSION_MASTER_PROJECT_DIR=tmp, SESSION_MASTER_DIR=tmp)
		res = subprocess.run([sys.executable, "-I", os.path.abspath(__file__), "--equivalence-driver", orig, KIT, fakebin], cwd=tmp,
		                     env=env, capture_output=True, text=True, timeout=1500)
		assert res.returncode == 0, res.stderr[-3000:]
		out = json.loads(res.stdout.strip().splitlines()[-1])
	finally:
		shutil.rmtree(tmp, ignore_errors=True)
	old, new = out["orig"], out["new"]
	if "kimi" not in old["providers"]:
		new["providers"] = [pid for pid in new["providers"] if pid != "kimi"]
		for key in ("tiers", "known"):
			new[key].pop("kimi", None)
	for key in old:
		if key == "helper_aliases":
			assert all(new[key].get(k) == v for k, v in old[key].items()), (key, old[key], new[key])
		else:
			assert old[key] == new[key], (key, old[key], new[key])


if __name__ == "__main__":
	if len(sys.argv) > 2 and sys.argv[1] == "--fake-driver":
		_fake_driver(sys.argv[2])
		sys.exit(0)
	if len(sys.argv) > 4 and sys.argv[1] == "--equivalence-driver":
		_equivalence_driver(sys.argv[2], sys.argv[3], sys.argv[4])
		sys.exit(0)
	failed = 0
	for name, fn in sorted(globals().items()):
		if name.startswith("test_") and callable(fn):
			try:
				fn()
				print("PASS", name)
			except Exception as exc:
				failed += 1
				print("FAIL", name, repr(exc)[:1500])
	print("ALL PASS" if not failed else "%d FAILED" % failed)
	sys.exit(1 if failed else 0)
