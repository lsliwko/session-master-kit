"""What the buttons do for tasks: reset, pause, edit, prioritize, start, close."""
import json
import os
import re
import subprocess
import sys

from smk.dashboard import actions_core
from smk.dashboard import shared
from smk.dashboard import task_tokens
from smk.dashboard import tasks


def _lookup_open_task(tid):
	"""Return open task dict for numeric tid (or None if not open/not found)."""
	try:
		n = int(str(tid).lstrip("Tt"))
	except (TypeError, ValueError):
		return None, "invalid task id"
	if n <= 0:
		return None, "task id must be positive"
	_open_lines, details = tasks._collect_tasks_detail()
	for t in details:
		if int(t.get("id") or 0) == n:
			return t, None
	return None, f"open task T{n} not found"


def _reset_task(tid):
	"""Use the guarded reopen command, which checks closed state and retains the original result."""
	if not re.fullmatch(r"[Tt]?[1-9][0-9]*", str(tid)):
		return False, "Invalid task id"
	n = str(tid).lstrip("Tt")
	env, _ = actions_core._master_env()
	cmd = [sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py")]
	try:
		result = subprocess.run(cmd + ["t-reopen", n, "--note", "Reset from dashboard"],
		                       cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20)
		if result.returncode:
			return False, (result.stderr or result.stdout or "Reset failed").strip()
		# Older project-owned progress plugins lack the reopen handler.
		if shared.TP is not None and task_tokens._load_task_progress_db()[0].get(int(n), {}).get("state") == "done":
			result = subprocess.run(cmd + ["t-est", n, "--state", "idle", "--pct", "0", "--by", "dashboard", "--note", "Reopened"],
			                       cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20)
			if result.returncode:
				return False, f"T{n} reopened but progress could not be refreshed"
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not reset task: {ex}"
	return True, f"T{n} reopened."


def _block_task_on_question(tid, qid=None, title=None, text=None):
	"""Run the ledger's t-block with the claimed master session, including q-add for a new question."""
	env, _ = actions_core._master_env()
	script = (
		"import json, sys\n"
		"sys.path.insert(0, sys.argv[1])\n"
		"import master\n"
		"from smk.cli import command_errors\n"
		"with command_errors():\n"
		"    from smk.base.flat import submod\n"
		"    n, qid, title, text = json.load(sys.stdin)\n"
		"    submod('ledger')\n"
		"    from smk.ledger import api as ledger\n"
		"    ledger.t_block(n, 'Q%d' % qid if qid else None, "
		"    question=(title, text) if qid is None else None, require_question=qid)\n"
	)
	try:
		proc = subprocess.run([sys.executable, "-I", "-c", script, shared.KIT_DIR], input=json.dumps([tid, qid, title, text]),
		                      cwd=shared.M.PROJECT, env=env, capture_output=True, timeout=20, **shared.PC.text_kwargs())
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not block task: {ex}"
	return proc.returncode == 0, (proc.stderr if proc.returncode and proc.stderr else proc.stdout).strip()


def _pause_task(tid, resume=False):
	"""Pause (or resume) open task T<tid> through the guarded master CLI and return (ok, message)."""
	if not re.fullmatch(r"[Tt]?[1-9][0-9]*", str(tid)):
		return False, "Invalid task id"
	n = str(tid).lstrip("Tt")
	env, _ = actions_core._master_env()
	cmd = [sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py"), "t-resume" if resume else "t-pause", n]
	if not resume:
		cmd.append("Paused from dashboard")
	try:
		result = subprocess.run(cmd, cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20)
	except (OSError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not {'resume' if resume else 'pause'} task: {ex}"
	if result.returncode:
		return False, (result.stderr or result.stdout or "Failed").strip()
	done = "resumed" if resume else "paused"
	try:
		subprocess.run(cmd[:3] + ["post", "--from", "dashboard", *actions_core._post_project("t", n), f"Task T{n} {done} from dashboard" + ("." if resume else ": stop work on it.")],
		               cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15)
	except (OSError, subprocess.TimeoutExpired):
		pass
	return True, f"T{n} {done}."


def _edit_task(tid, title, description, changes=None):
	"""Recheck eligibility server-side and submit through the normal guarded master CLI."""
	task, err = _lookup_open_task(tid)
	if err or not task.get("editable"):
		return False, err or "Only tasks that have never started can be edited"
	changes = changes or {}
	if changes.get("version", task["edit_version"]) != task["edit_version"]:
		return False, "Task changed while editing. Refresh and try again."
	if not isinstance(title, str) or not isinstance(description, str) or not title.strip() or len(title) > 200 or len(description) > 4000:
		return False, "Enter a title of up to 200 characters and a description of up to 4000 characters"
	n = task["id"]
	fields = ["--title", title, "--text", description.strip() or title]
	if "after" in changes and changes["after"] != task.get("after", ""):
		after = changes["after"]
		if not isinstance(after, str) or len(after) > 4000:
			return False, "Dependencies must be a list such as T271, version 11.5.0"
		fields += ["--after", after.strip() or "none"]
	if changes.get("category"):
		if changes["category"] not in shared.ledger.T_CATEGORIES:
			return False, "Invalid task category"
		fields += ["--category", changes["category"]]
	if "project" in changes:
		try:
			fields += ["--project", shared.ledger.task_project(changes["project"])]
		except ValueError as ex:
			return False, str(ex)
	progress = []
	if "importance" in changes:
		if changes["importance"] not in ("low", "medium", "high", "critical"):
			return False, "Invalid priority"
		progress += ["--importance", changes["importance"]]
	if "est" in changes:
		est = str(changes["est"]).strip()
		try:
			if shared.TP is None or len(est) > 30 or not est or shared.TP.parse_duration(est) > 2**63 - 1:
				return False, "Enter an estimate such as 30m or 2h"
		except (ValueError, OverflowError):
			return False, "Invalid estimate"
		progress += ["--est", est]
	override = None
	provider = changes.get("provider", task["override_provider"])
	model = changes.get("model", task["override_model"])
	if (provider, model) != (task["override_provider"], task["override_model"]):
		try:
			override = actions_core._validated_task_override(provider, model)
		except ValueError as ex:
			return False, str(ex)
	if "only_provider" in changes and str(changes["only_provider"] or "").strip().lower() != task.get("only_provider", ""):
		try:
			fields += ["--only-provider", actions_core._validated_only_provider(changes["only_provider"], override[0] if override is not None else provider) or "none"]
		except ValueError as ex:
			return False, str(ex)
	elif task.get("only_provider") and override is not None:
		try:
			actions_core._validated_only_provider(task["only_provider"], override[0])
		except ValueError as ex:
			return False, str(ex)
	env, _ = actions_core._master_env()
	cmd = [sys.executable, "-I", os.path.join(shared.KIT_DIR, "master.py")]
	try:
		result = subprocess.run(cmd + ["t-set", str(n)] + fields,
		                       cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20)
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Could not edit task: {ex}"
	if result.returncode:
		return False, (result.stderr or result.stdout or "Edit failed").strip()
	try:
		if progress and shared.TP is not None:
			# Never set state or progress when editing a pending task.
			result = subprocess.run(cmd + ["t-est", str(n), "--by", "dashboard"] + progress,
			                        cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20)
			if result.returncode:
				return False, "Task text saved, but priority or estimate update failed. Refresh to retry."
		elif progress:
			actions_core._save_task_priority_override(n, changes["importance"])
		if override is not None:
			actions_core._save_task_model_override(n, *override)
	except (OSError, ValueError, subprocess.TimeoutExpired) as ex:
		return False, f"Task text saved, but settings update failed: {ex}"
	return True, f"T{n} updated."


def _prioritize_task(tid):
	"""Bump open task T<tid> importance +1 (low -> medium -> high -> critical) and notify master inbox."""
	task, err = _lookup_open_task(tid)
	if err:
		return False, {"error": err}
	n = int(task["id"])
	title = task.get("title") or f"T{n}"
	cur = str(task.get("importance") or "medium").strip().lower()
	ladder = ["low", "medium", "high", "critical"]
	if cur not in ladder:
		cur = "medium"
	idx = ladder.index(cur)
	if idx >= len(ladder) - 1:
		return True, {
			"ok": True,
			"task_id": n,
			"prev_importance": "critical",
			"importance": "critical",
			"already_max": True,
			"message": f"T{n} is already CRITICAL (max priority).",
		}
	nxt = ladder[idx + 1]
	env, lock = actions_core._master_env()
	master_py = os.path.join(shared.KIT_DIR, "master.py")
	if shared.TP is not None:
		try:
			proc = subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(n),
					"--importance", nxt,
					"--by", "dashboard",
					"--note", f"Prioritized from dashboard ({cur} -> {nxt})",
				],
				cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20,
			)
		except Exception as ex:
			return False, {"error": f"failed to prioritize task: {ex}"}
		if proc.returncode != 0:
			return False, {"error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()}
	else:
		try:
			actions_core._save_task_priority_override(n, nxt)
		except Exception as ex:
			return False, {"error": f"failed to save priority: {ex}"}

	post_num = None
	try:
		p_post = subprocess.run(
			[
				sys.executable, "-I", master_py, "post", "--from", "dashboard", *actions_core._post_project("t", n),
				f"Task T{n} prioritized from dashboard: {cur.upper()} -> {nxt.upper()} ({title}).",
			],
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15,
		)
		if p_post.returncode == 0:
			m_post = re.search(r"posted #(\d+)", p_post.stdout or "")
			if m_post:
				post_num = int(m_post.group(1))
	except Exception:
		pass
	return True, {
		"ok": True,
		"task_id": n,
		"prev_importance": cur,
		"importance": nxt,
		"already_max": False,
		"inbox_post": post_num,
		"master": (lock or {}).get("name") or "(none)",
		"message": f"T{n} priority bumped: {cur.upper()} -> {nxt.upper()}.",
	}


def _start_task(tid):
	"""Start open task T<tid> immediately: mark in_progress, update ledger status, and trigger master."""
	task, err = _lookup_open_task(tid)
	if err:
		return False, {"error": err}
	n = int(task["id"])
	if task.get("waits_for"):
		return False, {"error": f"T{n} is BLOCKED: {task['waits_for']}"}
	if task.get("only_provider_blocked"):
		return False, {"error": f"T{n} is BLOCKED: only provider {task['only_provider']} may run it and {task['only_provider_blocked']}"}
	title = task.get("title") or f"T{n}"
	imp = str(task.get("importance") or "medium").strip().lower()
	env, lock = actions_core._master_env()
	master_py = os.path.join(shared.KIT_DIR, "master.py")
	warnings = []	# steps that failed without stopping the start

	if shared.TP is not None:
		try:
			proc = subprocess.run(
				[
					sys.executable, "-I", master_py, "t-est", str(n),
					"--state", "in_progress",
					"--by", "dashboard",
					"--note", "Started from dashboard",
				],
				cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20,
			)
		except Exception as ex:
			return False, {"error": f"failed to start task: {ex}"}
		if proc.returncode != 0:
			return False, {"error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()}

	try:
		p_st = subprocess.run(
			[sys.executable, "-I", master_py, "t-status", str(n), "doing: started from dashboard"],
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20,
		)
		if p_st.returncode != 0 and shared.TP is None:
			return False, {"error": (p_st.stderr or p_st.stdout or f"exit {p_st.returncode}").strip()}
		if p_st.returncode != 0:
			warnings.append("ledger status not updated: " + (p_st.stderr or p_st.stdout or f"exit {p_st.returncode}").strip())
	except Exception as ex:
		if shared.TP is None:
			return False, {"error": f"failed to update task status: {ex}"}
		warnings.append(f"ledger status not updated: {ex}")

	ov_bits = []
	if task.get("override_provider"):
		ov_bits.append(f"provider_override={task['override_provider']}")
	if task.get("override_model"):
		ov_bits.append(f"model_override={task['override_model']}")
	if task.get("only_provider"):
		ov_bits.append(f"only_provider={task['only_provider']}" + (
			"" if (lock or {}).get("provider") == task["only_provider"] else
			f" (the master runs {(lock or {}).get('provider') or 'another provider'}: delegate with `master.py brief JOB --provider {task['only_provider']} --task {n}`)"))
	meta_str = ", ".join([f"priority={imp}"] + ov_bits)
	inbox_text = (
		f"START TASK T{n} NOW (triggered from dashboard): {title} "
		f"[{meta_str}] — marked in_progress; master please begin execution immediately."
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

	# Also queue it as an immediate nudge for the master's session (a no-op for hosts without queued nudges)
	try:
		sid = (lock or {}).get("session_id")
		for prov in shared.P.iter_providers() if sid else ():
			prov.queue_nudge(shared.M.STATE, sid, f"DASHBOARD TRIGGER: {inbox_text}")
	except Exception:
		pass

	master_name = (lock or {}).get("name") or "(none)"
	msg = f"Started T{n} (in_progress)"
	if post_num is not None:
		msg += f" & triggered master {master_name} (#{post_num})."
	else:
		msg += f" for master {master_name}."
	if warnings:
		msg += " Warning: " + "; ".join(warnings)
	return True, {
		"ok": True,
		"task_id": n,
		"state": "in_progress",
		"inbox_post": post_num,
		"master": master_name,
		"message": msg,
		"warnings": warnings,
	}


def _close_task(tid, outcome="done", result=""):
	"""Close open task T<tid> via master.py t-done and notify master inbox."""
	try:
		n = int(str(tid).lstrip("Tt"))
	except (TypeError, ValueError):
		return False, "invalid task id"
	if n <= 0:
		return False, "task id must be positive"
	clean_out = str(outcome or "done").strip().lower()
	if clean_out not in ("done", "failed", "superseded", "cancelled", "duplicate"):
		return False, "invalid outcome"
	clean_res = re.sub(r"\s+", " ", str(result or "")).strip()
	if len(clean_res) > 4000:
		return False, "result exceeds 4000 chars"
	if not clean_res:
		clean_res = f"Closed from dashboard ({clean_out})"
	env, _lock = actions_core._master_env()
	master_py = os.path.join(shared.KIT_DIR, "master.py")
	try:
		proc = subprocess.run(
			[sys.executable, "-I", master_py, "t-done", str(n), "--outcome", clean_out, "--", clean_res],	# 10.8.1: "--": result may start with "-"
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=20,
		)
	except Exception as ex:
		return False, f"failed to close task: {ex}"
	if proc.returncode != 0:
		return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
	try:
		subprocess.run(
			[sys.executable, "-I", master_py, "post", "--from", "dashboard", *actions_core._post_project("t", n), f"Task T{n} closed from dashboard ({clean_out}): {clean_res[:200]}"],
			cwd=shared.M.PROJECT, env=env, capture_output=True, **shared.PC.text_kwargs(), timeout=15,
		)
	except Exception:
		pass
	return True, f"T{n} closed ({clean_out})."
