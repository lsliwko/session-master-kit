"""The warning of the Context window panel that no provider which may review has allowance left: the providers, the reviews that wait in
the queue and the reset times, from the quota the kit has read."""
import time

from smk.base.binding import for_master
from smk.agents import reviewers
from smk.dashboard import shared

_UNDER_PCT = 2	# the launcher starts nothing at or under this


def _empty(provider, quota):
	"""True when the queue would keep a job from PROVIDER, or a launch be refused, for its allowance."""
	if shared.P.get_provider(provider).agent_quota_advisory(quota.get("source")):
		return False
	skip = (quota.get("thresholds") or {}).get("skip_exhausted", True)	# off: what is left decides alone
	if quota.get("status") == "exhausted" and skip or shared.P.get_provider(provider).agent_quota_refusal(quota):
		return True
	left = quota.get("remaining_pct")
	return left is not None and left <= _UNDER_PCT


def _waiting():
	"""The number of reviews of this installation that wait in the queue."""
	from smk.base.flat import submod
	from smk.jobqueue import store	# on use: it imports the session's home, which the dashboard may not have
	from smk.agents import agent_context
	is_review = for_master(agent_context, submod).is_review	# the queue decides by the same check
	rows = store.load()["jobs"]
	return sum(1 for j in rows if j["kind"] == "agent" and j["state"] == "waiting" and j.get("state_dir") == shared.M.STATE and "start" in j
	           and (j["start"].get("review") or is_review(j["start"]["options"].get("kind"))))


def warning():
	"""-> {"providers": [{"id", "label", "resets_at"}], "waiting": N} while no reviewer has allowance left, else None."""
	if shared.PQ is None:
		return None
	try:
		settings = shared.P.saved_settings(shared.M.STATE, shared.M.CONFIG)
		lock = shared.M.read_lock() or {}
		master = lock.get("provider")
		names = reviewers.reviewers(settings, shared.M.CONFIG, master, shared.P)
		if names is None:	# every provider ticked: the enabled ones review
			on = reviewers.enabled(settings, master or shared.P.env_provider_hint() or shared.P.DEFAULT_PROVIDER, shared.P)
			names = [p for p in reviewers.agent_providers(shared.P) if p in on]
		found = []
		for name in names:
			quota = shared.PQ.probe_provider_quota(name, state_dir=shared.M.STATE, config=shared.M.CONFIG, general_settings=settings)
			if not _empty(name, quota):
				return None
			reset = quota.get("resets_epoch") or quota.get("resets_at")
			epoch = shared.PQ._parse_iso_epoch(reset)
			found.append({"id": name, "label": getattr(shared.P.get_provider(name), "LABEL", None) or name,
			              "resets_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch)) if epoch and epoch > time.time() else ""})
		return {"providers": found, "waiting": _waiting()} if found else None
	except (OSError, ValueError, KeyError, AttributeError):
		return None	# the panel is shown without the warning
