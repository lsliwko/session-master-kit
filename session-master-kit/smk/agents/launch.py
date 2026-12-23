"""Preflight checks for foreground jobs."""
import os
import re
import shlex
import sys

from smk.agents import registry, status_files
from smk.base import platform_compat as PC
from smk.base.flat import submod
from smk.session import home, identity


KIND_TIERS = dict(code="mid", hard="top", fix="mid", review="mid", sweep="light", translate="mid")


def kind_tier(kind, config):
	"""Merge project overrides with the standard foreground job kinds."""
	tiers = config.get("agent_kind_tiers", {})
	if not isinstance(tiers, dict):
		raise ValueError("agent_kind_tiers must map job kinds to tiers")
	tier = tiers.get(kind, KIND_TIERS.get(kind, "mid"))
	if tier not in ("light", "mid", "top", "deep"):
		raise ValueError(f"invalid model tier for {kind}")
	return tier


def check_model(provider, kind, model):
	"""Apply per-provider restrictions to tier choices, explicit overrides and resumes alike."""
	blocked = home.CONFIG.get("agent_block_light", {})
	kinds = blocked.get(provider, []) if isinstance(blocked, dict) else None
	if not isinstance(kinds, list):
		raise ValueError("agent_block_light must map providers to lists of job kinds")
	if model and kind in kinds:
		settings = home.P.saved_settings(home.STATE, home.CONFIG)
		tiers = home.P.model_tiers(home.CONFIG, settings)[provider]
		if model == tiers.get("light") or home.P.family_tier(model) == "light":
			raise ValueError(f"light models are disabled for {provider} {kind} jobs")


def import_session(provider, work):
	"""Recover a pre-registry session from an explicitly selected work folder. Never execute shell assignments."""
	path = work / "session.env"
	if not path.is_file():
		return provider.recover_session(work)
	values = {}
	for line in path.read_text(encoding="utf-8").splitlines():
		key, sep, value = line.partition("=")
		if sep and key in ("SESSION", "CONVERSATION", "ROOT", "MODEL", "KIND", "EFFORT"):
			parts = shlex.split(value)
			if len(parts) != 1:
				raise ValueError(f"invalid {key} in {path}")
			values[key] = parts[0]
	session = values.get(provider.AGENT_SESSION_KEY, "")
	if not identity.normalize_session_id(session):
		raise ValueError(f"invalid or missing {provider.NAME} session id in {path}")
	return dict(agent_id=session, root=values.get("ROOT"), job_kind=values.get("KIND") or "code",
	            observed_model=values.get("MODEL"), observed_effort=values.get("EFFORT"))


def tasks_for(job, requested, entry, follow_up):
	"""Keep an existing assignment across resumes and reject conflicting task links."""
	value = requested or (None if follow_up else os.environ.get("TASK"))
	linked = entry.get("tasks") or []
	prefix = re.sub(r"^(t\d+)[a-z]+-", r"\1-", job, flags=re.I)
	tasks = submod("ledger").parse_tasks(value) if value else linked or registry.infer_tasks(prefix)[0]
	if linked and set(tasks) != set(linked):
		raise ValueError("task assignment conflicts with registered job")
	if not tasks:
		print(f"agent-run: {job} has no task link (use --task N or TASK=N)", file=sys.stderr)
	return tasks


def check_copy(text, target, root, work, index, status, job, key="home"):
	"""Refuse references back into the original project (TARGET, the folder of project KEY) except the job's permitted outputs."""
	if os.path.realpath(root) == os.path.realpath(target):
		return
	originals = {str(target), os.path.realpath(target)}
	copy = submod("copies").read_registry().get(job) or {}
	if copy.get("path") and os.path.realpath(copy["path"]) == os.path.realpath(root):
		from smk.agents import briefs
		source = copy.get("source")
		if source:
			originals.update((source, os.path.realpath(source)))
		# Generated coordination instructions name the source and the master by design.
		text = text.replace("\r\n", "\n").replace(briefs._brief_copy_text(job, copy["path"], source), "")
		text = text.replace(f"{os.path.basename(home.REPO)} repo {home.REPO}.", "")
		text = text.replace(f"coordination project {home.REPO} holds the status file, registry and hard rules", "")
	text = text.replace("Read " + os.path.join(home.REPO, submod("hard_rules").rules_file()) + " first", "")
	text = PC.posix_path(text)
	if key != "home":	# the brief of an added project names its folder, its hard rules and the reports of its jobs by design
		text = text.replace("%s repo %s (" % (os.path.basename(target), PC.posix_path(str(target))), "").replace(PC.posix_path(submod("hard_rules").rules_name(key)), "")
		text = re.sub(re.escape(PC.posix_path(status_files.status_dir(key))) + r"/[\w.-]+\.md", "", text, flags=PC.regex_flags())
	end = r"""(?=$|[\s\x60"',;)\]]|\.(?:\s|$))"""
	for path in (root, work, index):
		prefix = re.escape(PC.posix_path(str(path)))
		text = re.sub(prefix + r"(?=/|" + end + r")", "", text, flags=PC.regex_flags())
	if status:
		text = re.sub(re.escape(PC.posix_path(status_files.status_abspath(status))) + end, "", text, flags=PC.regex_flags())
	if any(PC.names_path(text, path) for path in originals):
		raise ValueError("brief contains an absolute path into the original project; use paths in the working copy")


class QuotaRefused(ValueError):
	"""The provider has insufficient capacity for a new job."""


def quota_snapshot(provider):
	"""Refresh the short Gemini window on each invocation, respecting cache-only mode."""
	return submod("provider_quota").probe_provider_quota(provider, home.STATE, home.CONFIG, force_refresh=provider == "gemini")


def check_quota(provider):
	"""Use the same live, cached and manual quota signals as the dashboard."""
	quota = quota_snapshot(provider)
	if quota.get("status") == "login_required":
		raise ValueError(f"{provider}: {quota['detail']}")
	if provider == "gemini":
		for window in quota.get("windows") or [quota]:
			if any(window.get(k) in ("gemini-5h", "5h") for k in ("slot", "window")):
				pct = window.get("remaining_pct")
				if pct is not None and pct < 5:
					reset = window.get("resets_at") or "unknown"
					raise QuotaRefused(f"Gemini 5h quota {pct:g}% remaining, launch refused below 5%. Reset time {reset}")
	remaining = quota.get("remaining_pct")
	if remaining is None:
		return quota
	message = f"{provider} quota {remaining:g}% remaining"
	if remaining <= 2:
		raise QuotaRefused(message + ", launch refused")
	if remaining <= 10:
		print("agent-run: warning: " + message, file=sys.stderr)
	return quota
