"""Shared native worker evidence for the dashboard and task loop."""
import re


def eligible(entry, facts):
	"""Allow native proof only for an unresolved registration without a process launch."""
	return (facts["state"] in ("REGISTERED", "UNKNOWN")
	        and not (entry.get("worker_pid") or entry.get("launcher_pid") or entry.get("agent_run")))


def jobs(project, projects, providers, now):
	"""One observation per provider and child. Conflicting copies cannot prove liveness."""
	jobs = {}
	for key in projects.rows if projects else ("home",):
		root = projects.folder(key) if projects else project
		for provider in providers.iter_providers():
			try:
				rows = provider.native_agent_jobs(root, now=now)
			except Exception:
				continue  # Optional provider data cannot prevent a live refresh.
			for row in rows or ():
				if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k] for k in ("agent_id", "parent", "state")):
					continue
				identity = key, provider.NAME, row["agent_id"]
				job = dict(project_id=key, provider=provider.NAME, native_id=row["agent_id"],
				           native_path=row.get("agent_path", ""), parent=row["parent"], state=row["state"],
				           **{k: row[k] for k in ("description", "model", "active_at") if row.get(k)})
				known = jobs.setdefault(identity, job)
				if any(known[k] != job[k] for k in ("native_path", "parent", "state")):
					known["state"] = "UNKNOWN"
				elif known["state"] == "DONE":
					known["finished_at"] = max(known.get("finished_at") or 0, row.get("finished_at") or 0)
	return jobs.values()


def match(registry, lock, jobs, providers):
	"""Prefer provider IDs. Paths and exact brief slugs are local to one owner and parent thread."""
	ids, paths, briefs = {}, {}, {}
	for index, entry in enumerate(registry):
		if entry.get("kind") != "agent":
			continue
		project = entry.get("project_id", "home")
		provider = providers.canonical_provider(entry.get("provider") or lock.get("provider"))
		if entry.get("agent_id"):
			registered = ids.setdefault((project, provider, entry["agent_id"]), [])
			if not entry.get("archived"):
				registered.append(index)
			continue
		if (entry.get("archived") or entry.get("worker_pid") or entry.get("launcher_pid") or entry.get("agent_run")
		        or not lock.get("name") or entry.get("owner") != lock["name"] or project != lock.get("project_id", "home")):
			continue
		marker = re.search(r"(?:^|\s)agent_path=(/root/[\w./-]+)(?:\s|$)", entry.get("what") or "")
		if marker:
			paths.setdefault((provider, marker[1]), []).append(index)
		elif "registered by master.py brief" in (entry.get("what") or ""):
			slug = re.sub(r"^t\d+-|-\d{8}$", "", entry["agent"], flags=re.I)
			briefs.setdefault((provider, "/root/" + slug), []).append(index)
	matches, extra = {}, []
	parent = lock.get("thread_id") or lock.get("session_id")
	counts = {}
	for job in jobs:
		key = job["project_id"], job["provider"], job["parent"], job["native_path"]
		counts[key] = counts.get(key, 0) + 1
	for job in jobs:
		project, provider, path = job["project_id"], job["provider"], job["native_path"]
		candidates = ids.get((project, provider, job["native_id"]))
		if candidates == []:  # Only archived registrations own this ID.
			continue
		if candidates is None and path and job["parent"] == parent and project == lock.get("project_id", "home"):
			if counts[project, provider, parent, path] == 1:
				candidates = paths.get((provider, path)) or briefs.get((provider, path))
				if candidates and len(candidates) != 1:
					candidates = None
		fields = dict(project_id=project, provider=provider, native_id=job["native_id"], native_path=path)
		if job.get("active_at"):
			fields["last_activity"] = job["active_at"]
		if job.get("model"):
			fields["model"] = job["model"]
		if job["state"] == "DONE":
			fields["_finished_at"] = job.get("finished_at") or 0
		if candidates:
			if len(candidates) == 1:
				matches[candidates[0]] = dict(fields, state=job["state"])
			continue
		tasks = [int(n) for n in re.findall(r"\bT(\d{1,6})\b", job.get("description", ""))]
		extra.append(dict(fields, kind="agent", name=path or job.get("description") or job["native_id"],
		                  state=job["state"], source="native", devices=[], what=job.get("description", ""), status="", owner="",
		                  **({"tasks": tasks} if tasks else {})))
	return matches, extra


def states(registry, lock, facts, project, projects, providers, now):
	"""{index: state} of the eligible registry rows a native child proves RUNNING or DONE. FACTS lists the resolved facts per row."""
	if not any(entry.get("kind") == "agent" and eligible(entry, row) for entry, row in zip(registry, facts) if row):
		return {}
	matches, _ = match(registry, lock, jobs(project, projects, providers, now), providers)
	return {i: m["state"] for i, m in matches.items() if m["state"] != "UNKNOWN" and facts[i] and eligible(registry[i], facts[i])}
