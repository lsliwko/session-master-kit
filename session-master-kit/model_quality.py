#!/usr/bin/env python3
"""Permanent, zero-dependency model quality records for task routing."""
import argparse
import json
import os
import re
import sys
import time


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
PC = _KL.load("smk_platform_compat", os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform_compat.py"), shared=True)

LEVELS = ("very_low", "low", "medium", "high", "very_high")
QUALITY_LABELS = {"poor": 1, "fair": 2, "good": 3, "great": 4, "excellent": 5}


_SIZE_TAG = re.compile(r"^(\d[\d.]*[bkm]?|latest)(-[\w.-]+)?$", re.I)	# a model tag such as `8b`, `70b-instruct`, `latest`


_PROVIDERS = []


def _providers():
	"""The providers package (loaded from this folder once, no bytecode written), or None when it cannot be loaded."""
	if _PROVIDERS:
		return _PROVIDERS[0]
	try:
		import importlib.util
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = _KL.spec("session_master_providers", os.path.join(os.path.dirname(os.path.abspath(__file__)), "providers", "__init__.py"))
			mod = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(mod)
			_PROVIDERS.append(mod)
			return mod
		finally:
			sys.dont_write_bytecode = prev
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
	"""Return the quality store file: config `model_quality.file` (absolute, or relative to PROJECT_DIR), default docs/model-quality.jsonl."""
	quality = config.get("model_quality") if isinstance(config, dict) else {}
	path = quality.get("file") if isinstance(quality, dict) else None
	return path if path and os.path.isabs(path) else os.path.join(project_dir, path or "docs/model-quality.jsonl")


def load_records(project_dir, config=None):
	"""Return the quality records of the store as a list of dicts; blank, corrupt and non-object lines are skipped, a missing file gives []."""
	sf = PC.state_files()
	path = _store_path(project_dir, config)
	lines = sf.read_jsonl(path, sf.is_object)
	sf.report_damaged(path, [i for i, row, _ in lines if row is None])
	return [row for _, row, _ in lines if row is not None]


def _complexity(value):
	"""Normalise a complexity label: lower case, spaces and dashes become underscores (`Very High` -> `very_high`)."""
	return re.sub(r"[ -]+", "_", str(value or "").strip().lower())


def record_task_outcome(project_dir, task_id, models=None, complexity="", quality=None, confidence="", confidence_note="", category="", title="", note="", config=None):
	"""Append one task-outcome record (models, complexity, quality 1..5, confidence) to the store and return it; invalid values raise ValueError."""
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
	record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "task_id": str(task_id), "models": normalize_models(models),
		"complexity": level, "quality": int(quality) if quality is not None else None, "confidence": confidence,
		"confidence_note": str(confidence_note or "")[:300], "category": category, "title": title, "note": note}
	path = _store_path(project_dir, config)
	sf = PC.state_files()
	with sf.locked(path, suffix=".flock"):	# the name that projects already keep out of version control
		sf.append_jsonl(path, [record], fsync=True, ensure_ascii=False)
	return record


def summarize_by_provider_and_model(project_dir, config=None):
	"""Return {"by_provider": {...}, "by_model": {...}}: per key the task count, average quality, per-complexity averages, latest confidence and the highest complexity with average quality >= 3."""
	rows = {"by_provider": {}, "by_model": {}}
	for rec in load_records(project_dir, config):
		for item in normalize_models(rec.get("models")):
			# Each outcome contributes once to both its provider and model summary.
			for group, key in (("by_provider", item["provider"]), ("by_model", item["model"])):
				if not key:
					continue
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
	project = os.environ.get("SESSION_MASTER_PROJECT_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	P = _providers()
	config = P.load_config(project) if P else None	# `model_quality.file` applies to the command line too
	if a.cmd == "record":
		print(json.dumps(record_task_outcome(project, a.task_id, a.models, a.complexity, a.quality, a.confidence, a.confidence_note,
		                                     a.category, a.title, a.note, config=config), ensure_ascii=False))
	else:
		print(json.dumps(summarize_by_provider_and_model(project, config), indent=2 if a.json else None, ensure_ascii=False))


if __name__ == "__main__":
	main()
