"""Value formatting and favicon helpers of the dashboard (used by dashboard.py and the v2 API)."""
import base64
import html
import os
import time

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
REPOSITORY_URL = "https://github.com/lsliwko/session-master-kit"
TP = None	# the task-progress module; bind() sets it, _fmt_dur has a plain fallback while it is unbound


def _savings_note(savings):
	"""Return an HTML line explaining why the savings panel shows zeros, or "" when guard events exist."""
	if savings.get("reread", 0) + savings.get("tip", 0) + savings.get("context", 0):
		return ""
	if not savings.get("ledger_present"):
		return ("<p class='muted'>No savings recorded yet: guard-savings.jsonl does not exist in the state directory. "
		        "It is written by the reread-guard-hook.py and context-cap-hook.py PostToolUse hooks; "
		        "register them in the provider hook configuration to fill this panel.</p>")
	return ("<p class='muted'>No savings recorded yet: guard-savings.jsonl has no reread, tip or context events. "
	        "Verified savings stay 0 because the hooks advise after a tool call and cannot confirm a prevented read.</p>")


def bind(master, progress):
	"""Use the project context (master module and task-progress module) of the dashboard."""
	global M, TP
	M, TP = master, progress


def _rollup_token_buckets(buckets, days):
	"""Aggregate the trailing hourly buckets into daily bars for longer chart ranges."""
	window = list(buckets or [])[-int(days) * 24:]
	if days == 1:
		return window
	by_day = {}
	for b in list(buckets or []):
		if b.get("epoch") is not None:
			by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(b["epoch"])), []).append(b)
	rolled = []
	for key in sorted(by_day)[-int(days):]:
		group = by_day[key]
		row = {"epoch": group[0].get("epoch"), "hour": time.strftime("%b %d", time.localtime(group[0].get("epoch") or 0))}
		for key2 in ("input", "cache_creation", "output", "cache_read", "fresh", "requests"):
			row[key2] = sum(int(b.get(key2) or 0) for b in group)
		rolled.append(row)
	return rolled


def _fmt_k(n):
	"""Format a token count as `1.23M`, `45k` or a plain number."""
	if n >= 1_000_000:
		return f"{n / 1_000_000:.2f}M"
	if n >= 1_000:
		return f"{n / 1_000:.0f}k"
	return str(int(n))


def _fmt_dur(sec):
	"""Format a duration in seconds as a short text (`45s`, `3m`, `2h 5m`); a dash for None."""
	if TP is not None:
		return TP.format_duration(sec)
	if sec is None:
		return "—"
	s = int(abs(sec))
	if s < 60:
		return f"{s}s"
	h, rem = divmod(s, 3600)
	m = rem // 60
	return (f"{h}h {m}m" if h else f"{m}m")


def _recorded_session_timing(row):
	"""Older stats rows contain a span only. Never infer activity from that span."""
	start = row.get("start")
	start = start.strip() if isinstance(start, str) else ""
	def seconds(key):
		"""Non-negative integer seconds of ROW[key], or None when missing or invalid."""
		try:
			value = int(row.get(key))
			return value if value >= 0 else None
		except (TypeError, ValueError, OverflowError):
			return None
	duration_s = seconds("duration_s") or None
	active_s = seconds("active_s")
	basis = row.get("active_basis")
	if basis not in ("turns", "partial", "estimate") or active_s is None or duration_s is None or active_s > duration_s:
		active_s, basis = None, ""
	return {"start": start, "duration_s": duration_s, "active_s": active_s, "active_basis": basis}


def _active_time(row):
	"""Active time of a session row with a marker when it is partial or estimated."""
	suffix = {"partial": " (so far)", "estimate": " (est.)"}.get(row.get("active_basis"), "")
	return _fmt_dur(row.get("active_s")) + suffix


_FAVICON_SVG = (
	'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
	'<rect width="64" height="64" rx="14" fill="#0f1117"/>'
	'<rect x="4" y="4" width="56" height="56" rx="11" fill="none" stroke="#2b313f" stroke-width="2"/>'
	'<rect x="13" y="34" width="9" height="17" rx="2.5" fill="#58a6ff"/>'
	'<rect x="27" y="23" width="9" height="28" rx="2.5" fill="#3fb950"/>'
	'<rect x="41" y="14" width="9" height="37" rx="2.5" fill="#d29922"/>'
	'</svg>'
)
_FAVICON_DATA_URI = (
	"data:image/svg+xml,"
	+ _FAVICON_SVG.replace("%", "%25").replace("#", "%23").replace('"', "'").replace("<", "%3C").replace(">", "%3E")
)


def _load_favicon():
	"""Return (raw_bytes, mime_type, data_uri) from configured dashboard.favicon, kit favicon.png, or fallback SVG."""
	dcfg = M.CONFIG.get("dashboard") if isinstance(M.CONFIG.get("dashboard"), dict) else {}
	candidates = []
	if dcfg.get("favicon"):
		p = str(dcfg["favicon"])
		candidates.append(p if os.path.isabs(p) else os.path.join(M.PROJECT, p))
	candidates.append(os.path.join(KIT_DIR, "favicon.png"))
	for p in candidates:
		if os.path.isfile(p):
			try:
				with open(p, "rb") as f:
					raw = f.read()
				ext = os.path.splitext(p)[1].lower()
				mime = {".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml"}.get(ext, "image/png")
				uri = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
				return raw, mime, uri
			except OSError:
				pass
	return _FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8", _FAVICON_DATA_URI


def _render_provider_model_availability(pc, e=html.escape):
	"""Render only provider models with an explicit availability signal."""
	m_details = pc.get("models_detail") or []
	m_spans = []
	for md in m_details:
		m_name = str(md.get("name") or "")
		if not m_name:
			continue
		if md.get("available") is True:
			m_spans.append(f"<span class='gs-model-tag'>{e(m_name)}</span>")
	if m_spans and pc.get("model_discovery") == "known":
		return " · ".join(m_spans) + " <span class='muted'>Known models, availability not verifiable (no live listing)</span>"
	if m_spans:
		return " · ".join(m_spans)
	if pc.get("is_local") and pc.get("model_discovery") == "empty":
		return "<span class='muted'>No models installed</span>"
	if pc.get("is_local") and pc.get("model_discovery") == "unavailable":
		return f"<span class='muted'>{e(pc.get('model_list_note') or 'Model probe unavailable')}</span>"
	reason = "" if pc.get("is_local") else str(pc.get("model_list_note") or "")	# Provider.MODEL_LIST_NOTES of the discovery state
	if pc.get("selected_model"):
		return f"<span>Last selected locally: {e(pc['selected_model'])}</span> <span class='muted'>Access unverified</span>"
	if not pc.get("is_local"):
		tier_models = [str(x) for x in (pc.get("configured_models") or []) if str(x).strip()]
		if tier_models:
			why = reason or "no live model listing for this provider"
			return (" · ".join(f"<span class='gs-model-tag'>{e(x)}</span>" for x in tier_models)
			        + f" <span class='muted'>Built-in tier map, not verified for this account ({e(why)})</span>")
	if reason:
		return f"<span class='muted'>{e(reason[:1].upper() + reason[1:])}</span>"
	return "<span class='muted'>Model availability not verified by this kit (no model list source)</span>"
