"""Read-only explanations of task eligibility and live worker waits."""
import re

from smk.base import platform_compat as PC
from smk.base import timefmt


def dependency(tid, refs, reason):
	"""Describe all outstanding conditions. A date gates eligibility, never the actual start."""
	conditions = []
	dates = []
	for ref in refs:
		if re.fullmatch(r"Q[0-9]+", ref):
			conditions.append(ref + " is answered or closed")
		elif re.fullmatch(r"T[0-9]+", ref):
			conditions.append(ref + " closes or reaches pre-release")
		elif ref.startswith("agent "):
			conditions.append(ref + " finishes")
		elif ref.startswith("version "):
			conditions.append("the kit reaches " + ref)
		elif ref.startswith("author ") and len(ref.split()) > 1:
			conditions.append("the action is confirmed with t-dep-done %d %s" % (tid, ref.split()[1]))
		elif ref.startswith("date ") and (stamp := timefmt.parse_local(ref[5:])) is not None:
			dates.append(stamp)
		else:
			conditions.append(ref + " clears")
	if dates:
		conditions.append("the time reaches " + timefmt.format_local(max(dates), offset=True))
	return dict(kind="dependency", reason=reason or "Waiting for " + ", ".join(refs), retry_when=" and ".join(conditions))


def manual(note):
	"""Keep a manual or reported hold distinct from a scheduled retry."""
	reason = " ".join(str(note or "").split())
	if reason.lower().rstrip(":") in ("", "blocked", "waiting", "hold", "on hold", "on_hold"):
		reason = "No reason recorded"
	return dict(kind="hold", reason=reason,
	            retry_when="the hold is cleared manually (no automatic retry)")


def provider(name, reason):
	"""Use the current usability verdict without guessing a quota reset."""
	return dict(kind="provider", reason=f"{name} — {reason}", retry_when=f"{name} is usable again")


def lock_owner(info):
	"""Format advisory evidence without treating a missing or recycled PID as a release."""
	text = "owner unknown"
	if info.get("pid"):
		text = "recorded PID %s (%s)" % (info["pid"], info.get("owner_state") or "unknown")
	if info.get("acquired"):
		text += ", acquired " + timefmt.format_utc(info["acquired"])
	if info.get("waited_seconds") is not None:
		text += ", waited " + PC.format_seconds(info["waited_seconds"])
	return text


def worker(name, wait):
	"""Explain a current run observation. Poll periods and backoff caps are not deadlines."""
	resource = str(wait["resource"])
	reason = f"{name} waiting for {resource}" if name else resource
	if wait.get("holder"):
		reason += ", recorded holder " + str(wait["holder"])
	if resource.startswith("lock:"):
		if isinstance(wait.get("lease"), dict):
			reason += " (" + lock_owner(PC.state_files().lock_details(wait["lease"])) + ")"
		trigger = "the lease becomes available"
	elif resource == "load:heavy slot":
		trigger = "a heavy slot is available and the run is next in the queue"
	elif resource.startswith("load below "):
		trigger = "the load falls below " + resource[11:]
	else:
		trigger = "the resource becomes available"
	return dict(kind="worker", reason=reason, retry_when=trigger)
