#!/usr/bin/env python3
"""Contract of the split provider registry (any OS, Python 3.8+, stdlib only): the member set of providers/__init__.py equals the 11.9.0 tree
except the listed names, a process holds one registry per kit folder (every loader goes through kit_loader.providers), and a name patched on
the registry module reaches the modules of the package smk.providers that use it.
Usage: python3 -I tests/default/test-kit-providers-split.py"""
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = tkit.kit_dir(root=ROOT)
DATA = os.path.join(ROOT, "tests", "data")
ok = tkit.ok


def members(mod):
	"""Return {name: kind} of the public and private names of the module MOD (functions with their signature)."""
	out = {}
	for name in dir(mod):
		if name.startswith("__"):
			continue
		value = getattr(mod, name)
		if isinstance(value, types.ModuleType):
			out[name] = "module"
		elif inspect.isclass(value):
			out[name] = "class"
		elif callable(value):
			try:
				out[name] = "function" + str(inspect.signature(value))
			except (TypeError, ValueError):
				out[name] = "function(?)"
		else:
			out[name] = "value:" + type(value).__name__
	return out


def changed():
	"""Return the three lists of providers-names-changed.txt."""
	out, key = {"absent": [], "new": [], "signature": []}, None
	with open(os.path.join(DATA, "providers-names-changed.txt"), encoding="utf-8") as f:
		for line in f:
			line = line.split(" #")[0].strip()
			if line.startswith("["):
				key = line.strip("[]")
			elif line and not line.startswith("#"):
				out[key].append(line)
	return out


def child(code, kit=KIT):
	"""Run CODE in a fresh `python3 -I` with KIT as `kit`; return its stdout."""
	res = subprocess.run([sys.executable, "-I", "-c", "import sys\nkit = sys.argv[1]\nsys.path.insert(0, kit)\n" + code, kit], capture_output=True,
		text=True, timeout=120)
	assert res.returncode == 0, res.stderr[-1500:]
	return res.stdout


def test_member_set_equals_11_9_0():
	"""Names and signatures of the registry module equal the 11.9.0 tree, except the names listed in providers-names-changed.txt."""
	with open(os.path.join(DATA, "providers-names-11.9.0.json"), encoding="utf-8") as f:
		old = json.load(f)
	skip = changed()
	code = "import json, types, inspect, kit_loader\nmod = kit_loader.providers(kit)\n" + inspect.getsource(members) + "\nprint(json.dumps(members(mod)))\n"
	new = json.loads(child(code))
	assert new["probe_ollama_models"] == "function(timeout=0.5, *, report_timeout=False)", new["probe_ollama_models"]
	assert new["saved_settings"] == "function(state, config, *, path=None)", new["saved_settings"]
	assert new["state_dir"] == "function(project, config=None, *, use_environment=True)", new["state_dir"]
	assert set(old) - set(new) == set(skip["absent"]), sorted((set(old) - set(new)) ^ set(skip["absent"]))
	assert set(new) - set(old) == set(skip["new"]), sorted(set(new) - set(old) ^ set(skip["new"]))
	for name in sorted(set(old) & set(new)):
		if name not in skip["signature"]:
			assert old[name] == new[name], (name, old[name], new[name])


def test_one_registry_per_process():
	"""Loading master.py, the search scripts and the helper modules in one process runs providers/__init__.py once."""
	code = (
		"import kit_loader as K, os, sys\n"
		"K.install()\n"
		"for name in ('master', 'code-search', 'doc-search', 'helper_llm', 'feedback-ledger', 'model_quality', 'provider_quota', 'installer', 'context_tuning'):\n"
		"\tpath = os.path.join(kit, name + '.py')\n"
		"\tif os.path.isfile(path):\n"
		"\t\ttry:\n"
		"\t\t\tK.load('t_' + name.replace('-', '_'), path, shared=True)\n"
		"\t\texcept BaseException as exc:\n"
		"\t\t\tprint('LOADERR', name, repr(exc)[:200])\n"
		"print('COUNT', sum(1 for m in list(sys.modules.values()) if getattr(m, '__file__', None) == os.path.join(kit, 'providers', '__init__.py')))\n"
		"print('NAMES', sorted(n for n in sys.modules if n.startswith(('session_master_providers', 'smk_providers', 'smk_pq_providers', 'smk_installer_providers'))))\n")
	out = child(code)
	lines = {l.split(" ", 1)[0]: l for l in out.splitlines()}
	assert lines["COUNT"] == "COUNT 1", out
	assert lines["NAMES"].count(",") == 0 and "session_master_providers:" in lines["NAMES"], out


def test_hook_package_missing():
	"""Entry scripts without smk/hooks: the two write checks refuse the call, the others exit successfully (status line: its fallback text)."""
	with tempfile.TemporaryDirectory() as tmp:
		shutil.copy(os.path.join(KIT, "kit_loader.py"), tmp)
		for name in ("agent-brief-hook", "codex-patch-hook", "context-cap-hook", "main-context-hook", "reread-guard-hook", "write-gate-hook", "statusline"):
			path = shutil.copy(os.path.join(KIT, name + ".py"), tmp)
			res = subprocess.run([sys.executable, "-I", path], input="{}", text=True, capture_output=True, timeout=30)
			expected = "Claude\n" if name == "statusline" else ""
			if name in ("codex-patch-hook", "write-gate-hook"):
				assert (res.returncode, res.stdout) == (2, "") and "cannot load" in res.stderr, (name, res)
			else:
				assert (res.returncode, res.stdout, res.stderr) == (0, expected, ""), (name, res)


def test_no_second_loader_in_scripts():
	"""No script of the kit loads providers/__init__.py by path under an own module name (only kit_loader.providers does)."""
	bad = []
	for base, dirs, files in os.walk(KIT):
		dirs[:] = [d for d in dirs if d not in ("tests", "providers", "__pycache__", ".state", "smk")]
		for name in files:
			if name.endswith(".py") and name not in ("kit_loader.py", "dashboard_metrics.py"):	# the dashboard modules follow in their own step
				with open(os.path.join(base, name), encoding="utf-8") as f:
					text = f.read()
				if '"providers", "__init__.py"' in text:
					bad.append(name)
	assert not bad, bad


def test_two_kit_folders_two_registries():
	"""A second kit folder loaded in the same process has its own registry: its provider objects and its patched names stay apart."""
	with tempfile.TemporaryDirectory() as tmp:
		other = os.path.join(tmp, "session-master-kit")
		shutil.copytree(KIT, other, ignore=shutil.ignore_patterns(".state", "__pycache__"))
		code = (
			"import kit_loader as K\n"
			"a = K.providers(kit)\n"
			"b = K.providers(%r)\n"
			"a.DEFAULT_PROVIDER = 'patched'\n"
			"print(a is b, b.DEFAULT_PROVIDER, a.get_provider('claude') is b.get_provider('claude'), a._Self().DEFAULT_PROVIDER, b._Self().DEFAULT_PROVIDER)\n" % other)
		assert child(code).split() == ["False", "claude", "False", "patched", "claude"]


def test_patch_forwarding():
	"""A name assigned on the registry module reaches the module of the package that uses it, and the provider files through self.P."""
	code = (
		"import kit_loader as K, sys\n"
		"P = K.providers(kit)\n"
		"orig = P._probe_ollama_url\n"
		"P._probe_ollama_url = lambda url, timeout: ('patched', [])\n"
		"print(sys.modules['smk.providers.detection']._probe_ollama_url('u', 1))\n"
		"print(P.get_provider('ollama').P._probe_ollama_url('u', 1))\n"
		"del P._probe_ollama_url\n"
		"print(hasattr(sys.modules['smk.providers.detection'], '_probe_ollama_url'))\n")
	assert child(code).splitlines() == ["('patched', [])", "('patched', [])", "False"]


if __name__ == "__main__":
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
