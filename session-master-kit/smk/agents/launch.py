"""Preflight checks for foreground jobs."""
import os
import re
import shlex
import sys

from smk.base.binding import for_master
from smk.ledger import access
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


def weekly_left(provider):
	"""Percent left of the weekly allowance of PROVIDER, the smallest of its weekly windows; None = unknown."""
	try:
		from smk.usage import provider_quota
		quota = for_master(provider_quota, submod).probe_provider_quota(provider, home.STATE, home.CONFIG)
		rows = [w["remaining_pct"] for w in quota.get("windows") or [] if w.get("window") == "weekly" and w.get("remaining_pct") is not None]
		if rows:
			return min(rows)
		return quota.get("remaining_pct") if quota.get("window") == "weekly" else None
	except (OSError, ValueError, KeyError, TypeError, AttributeError):
		return None


def kind_effort(provider, kind, config, notes=None):
	"""The effort of agent_kind_efforts.<provider>.<kind> ("" = none set): a text, or {"effort": A, "below": PERCENT, "then": B}, which
	is B while less than PERCENT of the weekly allowance is left and A otherwise, also when that is unknown. Adds the reason to NOTES."""
	setting = config.get("agent_kind_efforts", {})
	kinds = setting.get(provider, {}) if isinstance(setting, dict) else None
	value = kinds.get(kind, "") if isinstance(kinds, dict) else None
	if isinstance(value, str):
		return value
	if not (isinstance(value, dict) and set(value) == {"effort", "below", "then"} and isinstance(value["effort"], str)
	        and isinstance(value["then"], str) and type(value["below"]) in (int, float)):
		raise ValueError('agent_kind_efforts must map providers to {job kind: effort or {"effort": E, "below": PERCENT, "then": E}}')
	left, below = weekly_left(provider), value["below"]
	low = left is not None and left < below
	effort = value["then" if low else "effort"]
	if notes is not None:
		share = "unknown share" if left is None else f"{left:g}%"
		notes.append(f"{kind} effort {effort} ({provider}: {share} of the weekly allowance left, limit {below:g}%)")
	return effort


BRIEF_REASON = re.compile(r"\(reason: (.+)\)\s*$")


def model_reason(provider, model, requested, option, brief_line):
	"""-> (reason, tier) of a top or deep MODEL, ("", None) for other tiers. The reason is OPTION (--model-reason) or the
	"(reason: ...)" of the brief's MODEL line BRIEF_LINE; ValueError without one of 20 to 500 characters."""
	P = home.P
	requested = (requested or "").strip().lower()
	tiers = P.model_tiers(home.CONFIG, P.saved_settings(home.STATE, home.CONFIG))
	tier = requested if requested in ("top", "deep") else P.premium_tier(model, provider, tiers) if model else None
	if not tier:
		return "", None
	named = BRIEF_REASON.search(brief_line or "")
	reason = " ".join((option or (named[1] if named else "")).split())
	if not 20 <= len(reason) <= 500:
		raise ValueError(f"{tier} models need --model-reason TEXT (20 to 500 characters), or a brief whose MODEL line has (reason: ...)")
	return reason, tier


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
	tasks = access.current(submod).parse_tasks(value) if value else linked or registry.infer_tasks(prefix)[0]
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
	from smk.copies import copies
	copy = for_master(copies, submod).read_registry().get(job) or {}
	if copy.get("path") and os.path.realpath(copy["path"]) == os.path.realpath(root):
		from smk.agents import briefs
		source = copy.get("source")
		if source:
			originals.update((source, os.path.realpath(source)))
		# Generated coordination instructions name the source and the master by design.
		text = text.replace("\r\n", "\n").replace(briefs._brief_copy_text(job, copy["path"], source), "")
		text = text.replace(f"{os.path.basename(home.REPO)} repo {home.REPO}.", "")
		text = text.replace(f"coordination project {home.REPO} holds the status file, registry and hard rules", "")
	from smk.agents import hard_rules as hard_rules_module
	hard_rules = for_master(hard_rules_module, submod)
	text = text.replace("Read " + os.path.join(home.REPO, hard_rules.rules_file()) + " first", "")
	for name in (None, key):	# the rules files that a brief names by design
		for path, _kinds, _files in (hard_rules.areas(name or "home") or {}).values():
			text = text.replace(path, "")
		if hard_rules.areas(name or "home") is not None:
			text = text.replace(hard_rules.rules_path(name or "home"), "")
	text = PC.posix_path(text)
	if key != "home":	# the brief of an added project names its folder, its hard rules and the reports of its jobs by design
		text = text.replace("%s repo %s (" % (os.path.basename(target), PC.posix_path(str(target))), "").replace(PC.posix_path(hard_rules.rules_name(key)), "")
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
	"""Probe the quota, anew for a provider with a short window, respecting cache-only mode."""
	refresh = home.P.get_provider(provider).QUOTA_ALWAYS_REFRESH
	from smk.usage import provider_quota
	return for_master(provider_quota, submod).probe_provider_quota(provider, home.STATE, home.CONFIG, force_refresh=refresh)


def check_quota(provider):
	"""Use the same live, cached and manual quota signals as the dashboard."""
	quota = quota_snapshot(provider)
	host = home.P.get_provider(provider)
	if host.agent_quota_advisory(quota.get("source")):
		print(f"agent-run: {provider}: {host.QUOTA_HINT}", file=sys.stderr)
		return host.worker_quota(quota)
	if quota.get("status") == "login_required":
		raise ValueError(f"{provider}: {quota['detail']}")
	refusal = host.agent_quota_refusal(quota)
	if refusal:
		raise QuotaRefused(refusal)
	remaining = quota.get("remaining_pct")
	if remaining is None:
		return quota
	message = f"{provider} quota {remaining:g}% remaining"
	if remaining <= 2:
		raise QuotaRefused(message + ", launch refused")
	if remaining <= 10:
		print("agent-run: warning: " + message, file=sys.stderr)
	return quota
