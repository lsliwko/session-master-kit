"""Adding tasks, the per-task model and priority overrides."""
import json
import os
import re
import subprocess
import sys
import time

from smk.base import bounds
from smk.dashboard import actions_core
from smk.dashboard import shared
from smk.dashboard import task_tokens


def _add_task(title, description="", importance="medium", est="", category="", provider="", model="", project=None, only_provider="", after=""):
	"""Add a new task via master.py (t-reg / t-add) and post it to the master inbox for triage & decision."""
	if not all(value is None or isinstance(value, str) for value in (title, description)):
		return False, {"error": "task title and description must be texts"}
	clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
	if not clean_title:
		return False, {"error": "task title cannot be empty"}
	if len(clean_title) > bounds.TITLE_MAX:
		return False, {"error": "task title exceeds %d chars" % bounds.TITLE_MAX}
	if not isinstance(after, str) or len(after) > bounds.TEXT_MAX:
		return False, {"error": "Dependencies must be a list such as T271, version 11.5.0"}
	L = shared.ledger
	use_home_default = project is None and shared.P.configured_project_name(shared.M.CONFIG)
	try:
		project = L.dashboard_task_project() if project is None else L.task_project(project)
	except ValueError as ex:
		return False, {"error": str(ex)}
	clean_desc = str(description or "").strip()
	if len(clean_desc) > bounds.TEXT_MAX:
		return False, {"error": "task description exceeds %d chars" % bounds.TEXT_MAX}
	if not clean_desc:
		clean_desc = clean_title
	clean_imp = str(importance or "medium").strip().lower()
	if clean_imp not in ("critical", "high", "medium", "low"):
		return False, {"error": "importance must be critical, high, medium, or low"}
	clean_cat = re.sub(r"\s+", "-", str(category or "").strip())
	if len(clean_cat) > 40 or clean_cat.startswith("-"):
		return False, {"error": "invalid category: at most 40 characters, not starting with -"}
	clean_est = re.sub(r"\s+", "", str(est or "").strip())
	if len(clean_est) > 30 or clean_est.startswith("-"):
		return False, {"error": "invalid estimate: use a duration such as 30m or 2h (at most 30 characters)"}
	try:
		clean_prov, clean_model = actions_core._validated_task_override(provider, model)
		clean_only = actions_core._validated_only_provider(only_provider, clean_prov)
	except ValueError as ex:
		return False, {"error": str(ex)}

	env, lock = actions_core._master_env()
	master_py = os.path.join(shared.KIT_DIR, "master.py")
	if not use_home_default:
		env["MASTER_TASK_PROJECT"] = project
	ov_parts = [x for x in (clean_prov, clean_model) if x]
	triage_note = (
		f"Submitted via dashboard (override: {' / '.join(ov_parts)}) — awaiting master triage"
		if ov_parts else "Submitted via dashboard — awaiting master triage"
	)

	register = shared.TP is not None and clean_est and "t-reg" in getattr(shared.TP, "_smk_progress_commands", ("t-reg",))
	if register:
		cmd = [
			sys.executable, "-I", master_py, "t-reg",
			"--title", clean_title,
			"--est", clean_est,
			"--importance", clean_imp,
			"--state", "idle",
			"--source", "dashboard",
			"--by", "dashboard",
			"--note", triage_note,
		]
		if clean_cat:
			cmd += ["--category", clean_cat]
		if clean_only:
			cmd += ["--only-provider", clean_only]
	else:
		cmd = [
			sys.executable, "-I", master_py, "t-add",
			"--title", clean_title,
			"--source", "dashboard",
		]
		if clean_cat:
			cmd += ["--category", clean_cat]
		if clean_only:
			cmd += ["--only-provider", clean_only]
	if clean_prov or clean_model:
		cmd += ["--pref-provider", clean_prov, "--pref-model", clean_model]
	if not register:
		cmd += ["--importance", clean_imp]
		if callable(getattr(shared.TP, "ledger_changes", None)) and clean_est:
			cmd += ["--est", clean_est]
	if after.strip():
		cmd += ["--after", after]
	cmd += ["--", clean_desc]	# F6: a description starting with "-" is not a flag

	try:
		proc = subprocess.run(cmd, cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20)
	except subprocess.TimeoutExpired as ex:
		output = ex.stdout or ""
		if isinstance(output, bytes):
			output = output.decode("utf-8", "replace")
		proc = subprocess.CompletedProcess(cmd, 1, output, "creation timed out. Check the task list before retrying")
	except Exception as ex:
		return False, {"error": f"failed to run task add: {ex}"}

	match = re.search(r"(?mi)^added T([1-9][0-9]*)\b", proc.stdout or "")
	if not match:
		error = (proc.stderr or proc.stdout or "Task ID unknown. Check the task list before retrying").strip()
		return False, {"error": error}
	tid = int(match.group(1))
	warnings = []
	if proc.returncode:
		warnings.append(f"T{tid} was created. Check its progress and retry only missing fields with t-est {tid}. "
		                + (proc.stderr or "").strip())
	if shared.TP is None:
		if clean_est:
			warnings.append("Estimate not saved because task progress is unavailable")

	# A custom t-est-only plugin owns its estimates outside the built-in progress implementation.
	if (shared.TP is not None and not register and clean_est and not callable(getattr(shared.TP, "ledger_changes", None))):
		try:
			p_est = subprocess.run([sys.executable, "-I", master_py, "t-est", str(tid), "--est", clean_est,
			                        "--importance", clean_imp, "--by", "dashboard"],
			                       cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15)
			if p_est.returncode:
				warnings.append(f"Check the estimate with t-est {tid}: " + (p_est.stderr or p_est.stdout).strip())
		except (OSError, subprocess.TimeoutExpired) as ex:
			warnings.append(f"Check the estimate with t-est {tid}: {shared.PC.subprocess_error(ex)}")

	# Route to master session inbox so master processes & decides
	meta_bits = [f"priority={clean_imp}", f"project={project}"]
	if clean_cat:
		meta_bits.append(f"category={clean_cat}")
	if clean_est:
		meta_bits.append(f"est={clean_est}")
	if clean_prov:
		meta_bits.append(f"provider_override={clean_prov}")
	if clean_model:
		meta_bits.append(f"model_override={clean_model}")
	if clean_only:
		meta_bits.append(f"only_provider={clean_only}")
	if project == L.PROJECT_UNDECIDED:
		meta_bits.append(f"NO PROJECT SET: set it now with `master.py t-project {tid if tid is not None else 'N'} NAME`")
	desc_snip = re.sub(r"\s+", " ", clean_desc).strip()
	if len(desc_snip) > 220:
		desc_snip = desc_snip[:217] + "..."
	tid_label = f"T{tid}" if tid is not None else "new task"
	inbox_text = (
		f"New task {tid_label} submitted from dashboard (needs master triage & decision): "
		f"{clean_title} [{', '.join(meta_bits)}] — {desc_snip}"
	)
	post_num = None
	try:
		p_post = subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", inbox_text, *actions_core._post_project("t", tid)],
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15,
		)
		if p_post.returncode == 0:
			m_post = re.search(r"posted #(\d+)", p_post.stdout or "")
			if m_post:
				post_num = int(m_post.group(1))
	except Exception:
		pass

	master_name = (lock or {}).get("name") or "(none)"
	msg = f"Added {tid_label}"
	if post_num is not None:
		msg += f" & sent to master inbox (#{post_num} -> {master_name})."
	else:
		msg += f" for master {master_name}."
	if warnings:
		msg += " Warning: " + "; ".join(warnings)
	return True, {
		"ok": True,
		"task_id": tid,
		"warnings": warnings,
		"inbox_post": post_num,
		"master": master_name,
		"provider_override": clean_prov,
		"model_override": clean_model,
		"only_provider": clean_only,
		"message": msg,
	}


