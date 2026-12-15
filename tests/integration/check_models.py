#!/usr/bin/env python3
"""Model listings (Ollama, Codex, OpenCode) and the helper LLM."""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import itlib
from itlib import Skip, TMP, STATE, KIT, ROOT, run, spawn, kill, free_port, temp_project, env_for, master_mod, modules, wrap


def _c_models_ollama():
	"""Ollama /api/tags on the configured ollama_host (or localhost) lists installed models."""
	P, _PQ = modules()
	host = P.ollama_host_setting()
	if not host and not shutil.which("ollama"):
		raise Skip("no ollama_host configured and no ollama binary")
	status, models = P.probe_ollama_models(timeout=5)
	if status == "empty":
		raise Skip("the server at %s answers but has no model installed" % P.ollama_base_url())
	assert status == "available", "probe status %r at %s" % (status, P.ollama_base_url())
	assert isinstance(models, list) and models, "no models listed"
	return "%d model(s) at %s, e.g. %s" % (len(models), P.ollama_base_url(), models[0])


def _c_models_codex():
	"""The Codex app-server lists the models the account can use."""
	_P, PQ = modules()
	if not shutil.which("codex"):
		raise Skip("codex not installed")
	models = PQ.P.get_provider("gpt")._probe_codex_models()
	assert isinstance(models, list) and models, "codex model listing: %r" % (models,)
	return "%d model(s), e.g. %s" % (len(models), models[0])


def _c_models_opencode():
	"""`opencode models` lists models (read-only CLI listing)."""
	exe = shutil.which("opencode")
	if not exe:
		raise Skip("opencode not installed")
	rc, out = run([exe, "models"], timeout=40)
	names = [l for l in out.splitlines() if "/" in l]
	assert rc == 0 and names, "opencode models rc=%d %s" % (rc, out[-200:])
	return "%d model(s), e.g. %s" % (len(names), names[0])


def _c_helper_status():
	"""`master.py helper status` runs against the project; with helper_llm enabled the server must answer."""
	enabled = bool((itlib.CONFIG.get("helper_llm") or {}).get("enabled")) or os.environ.get("SESSION_MASTER_HELPER_LLM")
	if not enabled:
		raise Skip("helper_llm not enabled in the project configuration")
	rc, out = run([sys.executable, "-I", os.path.join(KIT, "master.py"), "helper", "status", "--json"], env=env_for(itlib.PROJECT), cwd=itlib.PROJECT)
	assert rc == 0, "helper status rc=%d %s" % (rc, out[-300:])
	d = json.loads(out[out.index("{"):])
	assert d.get("reachable", d.get("server") and True), "helper server not reachable: %s" % out[-300:]
	return "reachable, model %s" % (d.get("model") or d.get("models") or "?")


def _c_helper_ask():
	"""One tiny chat answer from the configured free local helper model."""
	import helper_llm as H
	cfg = H.helper_config(itlib.CONFIG)
	if not cfg.get("enabled"):
		raise Skip("helper_llm not enabled in the project configuration")
	rc, out = run([sys.executable, "-I", os.path.join(KIT, "master.py"), "helper", "ask", "--timeout", "60", "Reply with the single word: ok"],
	              env=env_for(itlib.PROJECT), cwd=itlib.PROJECT, timeout=90)
	assert rc == 0 and out.strip(), "helper ask rc=%d %r" % (rc, out[-200:])
	return "answer %r" % out.strip()[:60]


CHECKS = [("models_ollama", wrap(_c_models_ollama)), ("models_codex", wrap(_c_models_codex)), ("models_opencode", wrap(_c_models_opencode)), ("helper_status", wrap(_c_helper_status)), ("helper_ask", wrap(_c_helper_ask))]
