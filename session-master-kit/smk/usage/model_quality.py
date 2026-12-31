#!/usr/bin/env python3
"""Permanent, zero-dependency model quality records for task routing."""
import argparse
import json
import os
import re
import time

from smk.base import platform_compat as PC
from smk.base import side_files
from smk.base.errors import KitError
from smk.ledger import host, places, revisions, store
from smk.project import folders
try:
	import smk_kit_loader as _KL
except ImportError:
	import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LEVELS = ("very_low", "low", "medium", "high", "very_high")
QUALITY_LABELS = {"poor": 1, "fair": 2, "good": 3, "great": 4, "excellent": 5}


_SIZE_TAG = re.compile(r"^(\d[\d.]*[bkm]?|latest)(-[\w.-]+)?$", re.I)	# a model tag such as `8b`, `70b-instruct`, `latest`


_PROVIDERS = []


def _providers():
	"""The providers package (loaded from this folder once, no bytecode written), or None when it cannot be loaded."""
	if _PROVIDERS:
		return _PROVIDERS[0]
	try:
		_PROVIDERS.append(_KL.providers(KIT_DIR))
		return _PROVIDERS[0]
	except Exception:
		return None


def _is_model_tag(left, right):
	"""True when `LEFT:RIGHT` is one model name with a tag (`qwen3:8b`) and LEFT is no known provider id."""
	if not _SIZE_TAG.match(right.strip()):
		return False
	P = _providers()
	return P is None or P.get_provider(left) is None


def normalize_models(raw_models, default_provider=""):
	"""Return a de-duplicated list of {"provider", "model", "role"} dicts from RAW_MODELS (a comma list, "provider:model" strings or dicts)."""
	if isinstance(raw_models, str):
		raw_models = raw_models.split(",")
	result, seen = [], set()
	for raw in raw_models or []:
		provider, model, role = default_provider, "", ""
		if isinstance(raw, dict):
			provider = str(raw.get("provider") or default_provider).strip()
			model = str(raw.get("model") or "").strip()
			role = str(raw.get("role") or "").strip()
		elif isinstance(raw, str):
			value = raw.strip()
			if ":" in value and not _is_model_tag(*value.split(":", 1)):
				provider, model = value.split(":", 1)
				provider, model = provider.strip(), model.strip()
			else:
				model = value
		if not model:
			continue
		item = {"provider": provider, "model": model, "role": role}
		key = tuple(item[k] for k in ("provider", "model", "role"))
		if key not in seen:
			seen.add(key)
			result.append(item)
	return result


def _store_path(project_dir, config=None):
	"""Resolve the same ledger as the task commands, including custom question locations."""
	with host.read_scope(REPO=project_dir, TOOLING=(config or {}).get("tooling") or {}):
		return places.ledger_path()


def load_records(project_dir, config=None):
	"""Return independent assessments and those recorded with task outcomes in revision order."""
	state = revisions.load(_store_path(project_dir, config))
	keys = (key for key in state.values if key.startswith("T") and "/assessment/" in key)
	return [state.values[key] for key in sorted(keys, key=state.versions.get)]


def _complexity(value):
	"""Normalise a complexity label: lower case, spaces and dashes become underscores (`Very High` -> `very_high`)."""
	return re.sub(r"[ -]+", "_", str(value or "").strip().lower())


def task_outcome(task_id, models=None, complexity="", quality=None, confidence="", confidence_note="", category="", title="", note=""):
	"""Validate one assessment for a standalone command or a task completion."""
	if not re.fullmatch(r"[Tt]?[1-9][0-9]*", str(task_id)):
		raise ValueError("invalid task ID")
	level = _complexity(complexity)
	if level and level not in LEVELS:
		raise ValueError("invalid complexity")
	if isinstance(quality, str) and quality.strip().lower() in QUALITY_LABELS:
		quality = QUALITY_LABELS[quality.strip().lower()]
	if quality is not None and not 1 <= int(quality) <= 5:
		raise ValueError("quality must be 1..5")
	confidence = str(confidence or "").strip().lower()
	if confidence and confidence not in ("low", "medium", "high"):
		raise ValueError("invalid confidence")
	return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "task_id": str(task_id), "models": normalize_models(models),
		"complexity": level, "quality": int(quality) if quality is not None else None, "confidence": confidence,
		"confidence_note": str(confidence_note or "")[:300], "category": category, "title": title, "note": note}


def record_task_outcome(project_dir, task_id, models=None, complexity="", quality=None, confidence="", confidence_note="", category="", title="", note="", config=None):
	"""Publish a standalone assessment under the shared project lock."""
	record = task_outcome(task_id, models, complexity, quality, confidence, confidence_note, category, title, note)
	path = _store_path(project_dir, config)
	with host.read_scope(PROJECT=project_dir, REPO=project_dir, KIT_FOLDER="session-master-kit", TOOLING=(config or {}).get("tooling") or {}):
		places.ledger_mode()
		store.kit_checkout_guard(path)
	lock = os.path.join(folders.state_dir(project_dir, config), "master.json")
	sf = PC.state_files()
	with sf.locked(lock, suffix=".flock"):
		actor, metadata = "master", {}
		if os.path.exists(lock) or os.environ.get("SESSION_MASTER_FENCE_TOKEN"):
			from smk.base import flat
			master = flat.MASTER or _KL.load("assessment_master", os.path.join(KIT_DIR, "master.py"), shared=True)
			if os.path.realpath(master.PROJECT) != os.path.realpath(project_dir) or master.master_blocks(master.session_pid(), locked=True):
				raise KitError("Only the master of this project can record an assessment")
			actor = (master.read_lock() or {}).get("name") or actor
			metadata.update(kit=master.kit_version(), fence=master.current_fence_token())
		with side_files.lock(path, suffix=".flock", old=store.OLD_SIDE_FILES):
			state = revisions.load(path, fresh=True)
			ref = "T" + str(task_id).lstrip("Tt")
			project = state.values.get(ref, {}).get("project_id", "home")
			revisions.publish(path, by=actor, project=project, ts=record["ts"], op="assessment",
			                  put={f"{ref}/assessment/{state.n + 1}": dict(record, project_id=project)}, base=state, **metadata)
	return record


def summarize_by_provider_and_model(project_dir, config=None):
	"""Return {"by_provider": {...}, "by_model": {...}}: per key the task count, average quality, per-complexity averages, latest confidence and the highest complexity with average quality >= 3."""
	rows = {"by_provider": {}, "by_model": {}}
	for rec in load_records(project_dir, config):
		counted = set()
		for item in normalize_models(rec.get("models")):
			# Each outcome contributes once to both its provider and model summary.
			for group, key in (("by_provider", item["provider"]), ("by_model", item["model"])):
				if not key or (group, key) in counted:
					continue
				counted.add((group, key))
				s = rows[group].setdefault(key, {"count": 0, "avg_quality": None, "by_complexity": {}, "latest_confidence": "", "confidence_notes": [], "recommended_max_complexity": ""})
				s["count"] += 1
				if rec.get("quality") is not None:
					s.setdefault("_quality", []).append(float(rec["quality"]))
				if rec.get("complexity") in LEVELS:
					c = s["by_complexity"].setdefault(rec["complexity"], {"count": 0, "avg_quality": None, "_q": []})
					c["count"] += 1
					if rec.get("quality") is not None: c["_q"].append(float(rec["quality"]))
				if rec.get("confidence"): s["latest_confidence"] = rec["confidence"]
				note = str(rec.get("confidence_note") or "").strip()
				if note and note not in s["confidence_notes"]: s["confidence_notes"].append(note)
	for group in rows.values():
		for s in group.values():
			q = s.pop("_quality", []); s["avg_quality"] = round(sum(q) / len(q), 2) if q else None
			s["confidence_notes"] = s["confidence_notes"][-3:]
			for level, c in s["by_complexity"].items():
				cq = c.pop("_q"); c["avg_quality"] = round(sum(cq) / len(cq), 2) if cq else None
			eligible = [level for level, c in s["by_complexity"].items() if c["avg_quality"] is not None and c["avg_quality"] >= 3]
			s["recommended_max_complexity"] = max(eligible, key=LEVELS.index) if eligible else ""
	return rows


def format_routing_hint(project_dir, enabled_providers=None, config=None):
	"""Return the one-line `MODEL QUALITY & CONFIDENCE` routing hint for the providers with recorded quality, or '' when there is none."""
	data = summarize_by_provider_and_model(project_dir, config)["by_provider"]
	keys = [p for p in (enabled_providers or data.keys()) if p in data]
	parts = []
	for p in keys:
		s = data[p]; avg = s["avg_quality"]
		if avg is None: continue
		level = s["recommended_max_complexity"] or "unknown"
		note = s["confidence_notes"][-1] if s["confidence_notes"] else ""
		conf = s["latest_confidence"] or "unknown"
		parts.append(f'{p} avg {avg:.1f}/5 ({s["count"]} tasks, up to {level}, conf: {conf}' + (f' — "{note}"' if note else "") + ")")
	return "MODEL QUALITY & CONFIDENCE: " + " | ".join(parts) if parts else ""


def main(argv=None):
	"""Command line: `record TASK_ID [--models ... --quality N ...]` appends a record, `summary [--json]` prints the per-provider and per-model summary."""
	p = argparse.ArgumentParser()
	sub = p.add_subparsers(dest="cmd", required=True)
	r = sub.add_parser("record")
	r.add_argument("task_id")
	for flag in ("--models", "--complexity", "--confidence", "--confidence-note", "--category", "--title", "--note"):
		r.add_argument(flag, default="")
	r.add_argument("--quality")
	s = sub.add_parser("summary")
	s.add_argument("--json", action="store_true")
	a = p.parse_args(argv)
	project = os.environ.get("SESSION_MASTER_PROJECT_DIR") or os.path.dirname(KIT_DIR)
	P = _providers()
	config = P.load_config(project) if P else None
	try:
		if a.cmd == "record":
			print(json.dumps(record_task_outcome(project, a.task_id, a.models, a.complexity, a.quality, a.confidence, a.confidence_note,
			                                     a.category, a.title, a.note, config=config), ensure_ascii=False))
		else:
			print(json.dumps(summarize_by_provider_and_model(project, config), indent=2 if a.json else None, ensure_ascii=False))
	except (KitError, ValueError) as exc:
		p.error(str(exc))


if __name__ == "__main__":
	main()
