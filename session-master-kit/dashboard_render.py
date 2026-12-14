"""Render dashboard snapshots as self-contained HTML for server and file use."""
import base64
import functools
import hashlib
import html
import json
import os
import time

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
REPOSITORY_URL = "https://github.com/lsliwko/session-master-kit"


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


def bind(master, progress, complexity_labels, max_instructions, read_settings):
	"""Use the same project context for static exports and the local HTTP server."""
	global M, TP, _COMPLEXITY_LABELS, _MAX_INSTRUCTIONS_LEN, _read_general_settings
	M, TP = master, progress
	_COMPLEXITY_LABELS, _MAX_INSTRUCTIONS_LEN = complexity_labels, max_instructions
	_read_general_settings = read_settings


@functools.lru_cache(maxsize=3)
def _asset(name):
	"""Keep static exports portable by embedding the three packaged assets."""
	with open(os.path.join(KIT_DIR, "assets", name), encoding="utf-8") as f:
		return f.read()


def _render_improvement_notes(notes, e, interactive=False):
	"""Render active ledger notes so improvement context is visible beside dashboard work."""
	if not notes:
		return "<p class='muted'>No open self-improvement notes.</p>"
	rows = []
	for note in notes:
		status = str(note.get("status") or "open")
		priority = str(note.get("priority") or "medium")
		meta = " · ".join(str(x) for x in (note.get("note_id"), note.get("provider_label") or note.get("provider"), str(note.get("created_at") or "")) if x)
		comments = "".join(
			f"<div class='task-meta muted'>{e(c.get('ts') or '')}</div><div style='white-space:pre-wrap'>{e(c.get('text') or '')}</div>"
			for c in note.get("comments", []))
		button = (f"<button class='reset-btn' type='button' data-comment-note='{e(note['note_id'])}'>Comment</button>"
		          if interactive else "")
		next_html = f"<div class='task-meta' style='margin-top:5px'><b>Next:</b> {e(note.get('recommendation'))}</div>" if note.get("recommendation") else ""
		rows.append(
			f"<div class='task-item'>"
			f"<div class='task-head'><span class='task-title'><b>{e(note.get('note_id') or '')}</b> · {e(note.get('title') or '')}</span>"
			f"<span class='pill-group'><span class='pill imp-{e(priority)}'>{e(priority)}</span><span class='pill pill-{e(status)}'>{e(status)}</span></span></div>"
			f"<div class='task-meta muted'>{e(meta)}</div>"
			f"<div style='margin-top:5px;white-space:pre-wrap'>{e(note.get('details') or '')}</div>"
			+ next_html + comments + button + "</div>"
		)
	return "<div class='improvement-notes-list'>" + "".join(rows) + "</div>"

_PROV_LABELS = {"all": "All providers", "claude": "Claude Code", "gemini": "Gemini", "gpt": "OpenAI / GPT"}


def _render_token_chart_24h(buckets_by_prov, e, chart_id="chart", range_label="last 24 hours", include_provider_select=True, tables=None):
	"""Render a range-specific SVG stacked bar chart while retaining shared provider and series controls.

	TABLES maps a provider key to (fresh table HTML, all table HTML) from _hour_table(); each table is placed below its chart inside the
	same series container, so the provider, range and fresh/all toggles show and hide it together with the chart."""
	if isinstance(buckets_by_prov, list):
		buckets_by_prov = {"all": buckets_by_prov}
	if not buckets_by_prov or not buckets_by_prov.get("all"):
		return "", f"<p class='muted'>No token usage in {e(range_label)}</p>"

	prov_keys = ["all"] + [p for p in ("claude", "gemini", "gpt") if p in buckets_by_prov]
	for p in sorted(buckets_by_prov):
		if p not in prov_keys:
			prov_keys.append(p)

	def _build_svg(buckets, include_cache):
		"""Build the SVG bar chart of hourly token buckets (with or without cache reads)."""
		w, h = 720, 172
		pad_l, pad_r, pad_t, pad_b = 46, 12, 12, 26
		plot_w = w - pad_l - pad_r
		plot_h = h - pad_t - pad_b
		vals = [
			(b.get("input") or 0) + (b.get("cache_creation") or 0) + (b.get("output") or 0) + ((b.get("cache_read") or 0) if include_cache else 0)
			for b in buckets
		]
		ymax = max(vals) if any(vals) else 1000
		grid = []
		for frac in (0.0, 0.5, 1.0):
			y = pad_t + plot_h * (1.0 - frac)
			yv = int(round(ymax * frac))
			grid.append(f"<line x1='{pad_l}' y1='{y:.1f}' x2='{w - pad_r}' y2='{y:.1f}' stroke='#2b313f' stroke-dasharray='2,3'/>")
			grid.append(f"<text x='{pad_l - 6}' y='{y + 3:.1f}' text-anchor='end' fill='#8b949e' font-size='10'>{e(_fmt_k(yv))}</text>")
		slot_w = plot_w / float(len(buckets))
		bar_w = max(6.0, slot_w - 6.0)
		bars = []
		labels = []
		for idx, b in enumerate(buckets):
			x = pad_l + idx * slot_w + (slot_w - bar_w) / 2.0
			segs = []
			if include_cache:
				segs.append(("cache_read", b.get("cache_read") or 0, "#d29922"))
			segs.append(("input", b.get("input") or 0, "#58a6ff"))
			segs.append(("cache_creation", b.get("cache_creation") or 0, "#a371f7"))
			segs.append(("output", b.get("output") or 0, "#3fb950"))
			tip = (
				f"{b.get('hour', '')} ({b.get('requests', 0)} reqs)\n"
				f"Input: {_fmt_k(b.get('input') or 0)} · Cache create: {_fmt_k(b.get('cache_creation') or 0)}\n"
				f"Output: {_fmt_k(b.get('output') or 0)} · Cache read: {_fmt_k(b.get('cache_read') or 0)}"
			)
			cur_y = pad_t + plot_h
			group_rects = []
			for _name, val, color in segs:
				if val <= 0:
					continue
				sh = max(1.5, (val / float(ymax)) * plot_h)
				cur_y -= sh
				group_rects.append(f"<rect x='{x:.1f}' y='{cur_y:.1f}' width='{bar_w:.1f}' height='{sh:.1f}' fill='{color}' rx='1.5'/>")
			if not group_rects:
				group_rects.append(f"<rect x='{x:.1f}' y='{pad_t + plot_h - 1.5:.1f}' width='{bar_w:.1f}' height='1.5' fill='#2b313f'/>")
			bars.append(f"<g><title>{e(tip)}</title>{''.join(group_rects)}</g>")
			if idx % max(1, len(buckets) // 6) == 0 or idx == len(buckets) - 1:
				lx = x + bar_w / 2.0
				labels.append(f"<text x='{lx:.1f}' y='{h - 6}' text-anchor='middle' fill='#8b949e' font-size='10'>{e(b.get('hour', ''))}</text>")
		return (
			f"<svg viewBox='0 0 {w} {h}' style='width:100%;height:auto;display:block' role='img' aria-label='Token usage {e(range_label)}'>"
			f"{''.join(grid)}{''.join(bars)}{''.join(labels)}</svg>"
		)

	opts = []
	views = []
	for p in prov_keys:
		buckets = buckets_by_prov[p]
		tot_in = sum(b.get("input") or 0 for b in buckets)
		tot_cc = sum(b.get("cache_creation") or 0 for b in buckets)
		tot_out = sum(b.get("output") or 0 for b in buckets)
		tot_cr = sum(b.get("cache_read") or 0 for b in buckets)
		tot_req = sum(b.get("requests") or 0 for b in buckets)
		lbl = _PROV_LABELS.get(p, p.capitalize())
		opts.append(f"<option value='{e(p)}'>{e(lbl)}{f' ({tot_req})' if p != 'all' and tot_req else ''}</option>")
		# Prepare HTML outside f-string expressions for Python 3.8 through 3.11.
		creation_legend = f'<span><i style="background:#a371f7"></i>Cache create <b>{_fmt_k(tot_cc)}</b></span>' if tot_cc else ""
		legend = (
			"<div class='chart-legend'>"
			f"<span><i style='background:#58a6ff'></i>Input <b>{_fmt_k(tot_in)}</b></span>"
			f"<span><i style='background:#3fb950'></i>Output <b>{_fmt_k(tot_out)}</b></span>"
			f"{creation_legend}"
			f"<span><i style='background:#d29922'></i>Cache read <b>{_fmt_k(tot_cr)}</b></span>"
			f"<span class='muted'>{tot_req:,} reqs</span>"
			"</div>"
		)
		disp = "" if p == "all" else " style='display:none'"
		id_prefix = "smk-chart" if chart_id == "chart" else f"smk-chart-{e(chart_id)}"
		fresh_id = f' id="{id_prefix}-fresh"' if p == "all" else ""
		all_id = f' id="{id_prefix}-all"' if p == "all" else ""
		tbl_fresh, tbl_all = (tables or {}).get(p) or ("", "")
		views.append(
			f"<div class='chart-prov-view' data-chart-prov='{e(p)}'{disp}>"
			f"<div class='chart-mode-fresh'{fresh_id}>{_build_svg(buckets, False)}{tbl_fresh}</div>"
			f"<div class='chart-mode-all'{all_id} style='display:none'>{_build_svg(buckets, True)}{tbl_all}</div>"
			f"{legend}"
			f"</div>"
		)
	select_html = f"<select id='smk-chart-provider' class='chart-select' aria-label='Filter token chart by provider'>{''.join(opts)}</select>" if include_provider_select else ""
	return select_html, f"<div class='chart-wrap'>{''.join(views)}</div>"


_TOKEN_CHART_RANGES = (("24h", "24 hours", 1), ("weekly", "Weekly", 7), ("2weeks", "2 weeks", 14), ("monthly", "Monthly", 30))


def _rollup_token_buckets(buckets, days):
	"""Aggregate the trailing hourly buckets into daily bars for longer chart ranges."""
	window = list(buckets or [])[-int(days) * 24:]
	if days == 1:
		return window
	rolled = []
	for start in range(0, len(window), 24):
		group = window[start:start + 24]
		if not group:
			continue
		row = {"epoch": group[0].get("epoch"), "hour": time.strftime("%b %d", time.localtime(group[0].get("epoch") or 0))}
		for key in ("input", "cache_creation", "output", "cache_read", "fresh", "requests"):
			row[key] = sum(int(b.get(key) or 0) for b in group)
		rolled.append(row)
	return rolled


def _render_token_chart_ranges(buckets_by_prov, e, chart_key, default_range, include_provider_select=False):
	"""Render selectable hourly/daily chart views with the requested range selected by default."""
	select_id = "smk-chart-range-" + chart_key
	select = "<select id='%s' class='chart-select chart-range-select' data-chart-range-select='%s' aria-label='%s token usage range'>%s</select>" % (
		e(select_id), e(chart_key), e(chart_key.title()), "".join(
			"<option value='%s'%s>%s</option>" % (e(key), " selected" if key == default_range else "", e(label))
			for key, label, _days in _TOKEN_CHART_RANGES
		))
	provider_select = ""
	views = []
	for key, label, days in _TOKEN_CHART_RANGES:
		rolled = {prov: _rollup_token_buckets(rows, days) for prov, rows in (buckets_by_prov or {}).items()}
		tables = {prov: (_hour_table(rows, days, False, e), _hour_table(rows, days, True, e)) for prov, rows in (buckets_by_prov or {}).items()}
		range_dom_id = "chart" if chart_key == "upper" and key == "24h" else chart_key + "-" + key
		this_select, chart_html = _render_token_chart_24h(
			rolled, e, chart_id=range_dom_id, range_label=label,
			include_provider_select=include_provider_select and key == "24h", tables=tables,
		)
		if this_select:
			provider_select = this_select
		display = "" if key == default_range else " style='display:none'"
		views.append("<div class='chart-range-view' data-chart-range='%s'%s>%s</div>" % (e(key), display, chart_html))
	return provider_select, select, "<div class='chart-range-group' data-chart-group='%s'>%s</div>" % (e(chart_key), "".join(views))


def _hour_table(buckets, days, include_cache, e):
	"""Return the tokens-per-hour table (HTML) below a token chart: one row per local day, columns 00..23 and a day total.

	BUCKETS are the hourly buckets the chart is built from (dict with epoch, input, cache_creation, output, cache_read, requests);
	the daily rollup is not used. A cell is the token count of that hour in the chart's series: input + cache creation + output, plus
	cache read when INCLUDE_CACHE. DAYS = 1 gives one row "last 24 h" whose column is the local hour of day of each of the last 24
	buckets (so it covers exactly the chart window); longer ranges give the newest DAYS local calendar days, newest first (the oldest
	row is partial when the hourly data starts mid-day, hours not yet reached stay empty). Cells are heat-shaded in five steps relative
	to the busiest cell of the table, and the title of a non-empty cell holds the hour, the request count and the token split.

	Hour attribution: a request counts in the bucket of its own timestamp (the hour the request was made), not in the hour the session
	started, so a session spanning midnight fills cells of both days. Where daylight saving repeats an hour its two buckets are added
	into one cell; a skipped hour stays empty.
	"""
	rows = [b for b in (buckets or []) if b.get("epoch") is not None]
	if not rows:
		return ""
	if days == 1:
		groups = [("last 24 h", rows[-24:])]
	else:
		by_day = {}
		for b in rows:
			by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(b["epoch"])), []).append(b)
		groups = [(time.strftime("%b %d", time.localtime(by_day[k][0]["epoch"])), by_day[k]) for k in sorted(by_day)[-int(days):][::-1]]

	def split(b):
		"""Return the token counts of one bucket."""
		return [int(b.get(k) or 0) for k in ("input", "cache_creation", "output", "cache_read")]

	table = []
	biggest = 1
	for label, group in groups:
		cells = {}
		for b in group:
			t = time.localtime(b["epoch"])
			cell = cells.setdefault(t.tm_hour, {"day": time.strftime("%Y-%m-%d", t), "split": [0, 0, 0, 0], "requests": 0})
			cell["split"] = [x + y for x, y in zip(cell["split"], split(b))]
			cell["requests"] += int(b.get("requests") or 0)
		for cell in cells.values():
			sp = cell["split"]
			cell["value"] = sp[0] + sp[1] + sp[2] + (sp[3] if include_cache else 0)
			biggest = max(biggest, cell["value"])
		table.append((label, cells))
	body = []
	for label, cells in table:
		tds = []
		for hour in range(24):
			cell = cells.get(hour)
			if not cell or cell["value"] <= 0:
				tds.append("<td></td>")
				continue
			sp = cell["split"]
			tip = (f"{cell['day']} {hour:02d}:00 ({cell['requests']} reqs)\n"
			       f"Input: {_fmt_k(sp[0])} · Cache create: {_fmt_k(sp[1])}\nOutput: {_fmt_k(sp[2])} · Cache read: {_fmt_k(sp[3])}")
			level = max(1, min(5, -(-5 * cell["value"] // biggest)))
			tds.append(f"<td class='heat-{level}' title='{e(tip)}'>{e(_fmt_k(cell['value']))}</td>")
		total = sum(c["value"] for c in cells.values())
		body.append(f"<tr><th scope='row'>{e(label)}</th>{''.join(tds)}<td class='hour-total'>{e(_fmt_k(total)) if total else ''}</td></tr>")
	head = "".join(f"<th>{h:02d}</th>" for h in range(24))
	kind = "all tokens" if include_cache else "fresh tokens"
	return (f"<div class='hour-table-wrap'><table class='hour-table' aria-label='Tokens per hour, {kind}'>"
	        f"<thead><tr><th>Day</th>{head}<th>Total</th></tr></thead><tbody>{''.join(body)}</tbody></table></div>")


def _fmt_k(n):
	"""Format a token count as `1.23M`, `45k` or a plain number."""
	if n >= 1_000_000:
		return f"{n / 1_000_000:.2f}M"
	if n >= 1_000:
		return f"{n / 1_000:.0f}k"
	return str(int(n))


def _context_tuning_html(tuning, current_model=""):
	"""Return the one-line context-panel note with the tuned master limits per model and the last recompute ("" without a result).

	TUNING is context_tuning.active_summary(); the model of the master session is shown first. With tuning off the line says that
	the limits are only a recommendation.
	"""
	if not isinstance(tuning, dict) or not tuning.get("models"):
		return ""
	e = html.escape
	models = sorted(tuning["models"].items(), key=lambda kv: (kv[0] != current_model, kv[0]))
	parts = []
	for model, m in models[:4]:
		if not isinstance(m, dict) or type(m.get("hard")) is not int:
			continue
		soft = m.get("soft")
		parts.append(f"{e(model)} {_fmt_k(m['hard'])}" + (f"/{_fmt_k(soft)}" if type(soft) is int else ""))
	if not parts:
		return ""
	label = "Tuned limits" if tuning.get("enabled") else "Tuning off · suggested"
	computed = str(tuning.get("computed") or "")
	when = f" · recomputed {e(computed[5:16].replace('T', ' '))}" if len(computed) >= 16 else ""
	title = ("Master context limits per model, hard/soft, tuned from the session statistics (last recompute %s). "
	         "Trend: master.py context-tune --history" % (computed or "unknown"))
	return (f"<div class='muted context-tuning' style='font-size:11px' title='{e(title)}'>"
	        f"{label}: {' · '.join(parts)}{when}</div>")


def _fmt_bytes(n):
	"""Format a byte count with a binary unit (B, KB, MB, GB, TB)."""
	n = float(n or 0)
	if n < 1024:
		return f"{int(n)} B"
	for unit in ("KB", "MB", "GB", "TB"):
		n /= 1024.0
		if n < 1024.0 or unit == "TB":
			return f"{n:.2f} {unit}" if n < 10 else (f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}")
	return f"{n:.1f} TB"


def _fmt_ms(ms):
	"""Format milliseconds with a precision that shrinks as the value grows; a dash for None."""
	if ms is None:
		return "—"
	v = float(ms)
	if v < 10.0:
		return f"{v:.2f} ms"
	if v < 100.0:
		return f"{v:.1f} ms"
	return f"{v:.0f} ms"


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


def _render_task_cards(tasks_detail, fallback_open_tasks, e, closable=False, resettable=False):
	"""Render task cards as HTML; without task details, fall back to a plain list of open task lines."""
	if not tasks_detail:
		if not fallback_open_tasks:
			return "<p class='muted'>No open tasks</p>"
		return "<ul>" + "".join(f"<li>{e(t)}</li>" for t in fallback_open_tasks) + "</ul>"

	items = []
	for t in tasks_detail:
		tid = t.get("id", t.get("task_id", ""))
		title = t.get("title") or ""
		state = t.get("state") or "idle"
		state_label = "DONE, PRE-RELEASE" if state == "prerelease" else state.replace("_", " ").upper()
		imp = (t.get("importance") or "medium").lower()
		imp_label = imp.upper()
		try:
			pct = max(0, min(100, int(t.get("progress_pct") or 0)))
		except (TypeError, ValueError):
			pct = 0
		est = t.get("est_seconds")
		init_est = t.get("initial_est_seconds")
		elapsed = t.get("elapsed_seconds") or 0
		rem = t.get("remaining_seconds")
		overdue = bool(t.get("overdue"))
		eta_disp = t.get("eta_display") or "—"
		updated_by = t.get("updated_by") or ""
		progress_source = t.get("progress_source") or "none"
		progress_label = "reported" if progress_source == "explicit" else ("estimate-derived" if progress_source == "time" else "")
		note = t.get("note") or t.get("task") or ""

		if overdue or state == "failed":
			bar_cls = "danger"
		elif state == "prerelease":
			bar_cls = "ok"
		elif state in ("blocked", "paused"):
			bar_cls = "warn"
		elif state in ("done", "review"):
			bar_cls = "ok"
		elif state == "in_progress":
			bar_cls = "accent"
		else:
			bar_cls = "idle"

		est_txt = _fmt_dur(est) if est is not None else "no est"
		if init_est is not None and est is not None and init_est != est:
			est_txt += f" (was {_fmt_dur(init_est)})"

		pct_text = "—" if progress_source == "none" and not pct else f"{pct}%"
		progress_meta = f" <span class='muted'>({progress_label})</span>" if progress_label else ""
		project = t.get("project") or ""
		meta_parts = [e(project or "Unassigned"), f"<b id='task-progress-label-{e(str(tid))}'>{pct_text}</b>{progress_meta}", f"Est {est_txt}"]
		if state == "paused":
			meta_parts.append("Paused")
		elif state == "prerelease":
			meta_parts.append("Done, pre-release")
		elif state == "idle":
			meta_parts.append("Not started")
		elif state == "done":
			meta_parts.append(f"Actual {_fmt_dur(elapsed)}")
		else:
			meta_parts.append(f"Elapsed {_fmt_dur(elapsed)}")
			if overdue and rem is not None:
				meta_parts.append(f"<span class='overdue'>Overdue +{_fmt_dur(abs(rem))}</span>")
			elif rem is not None:
				meta_parts.append(f"Rem {_fmt_dur(rem)}")
			if eta_disp and eta_disp != "—":
				meta_parts.append(f"ETA <b>{e(eta_disp)}</b>")
		_ae, _aa = t.get("agent_elapsed_s"), t.get("agent_active_s")
		if _ae:
			meta_parts.append(f"Agent elapsed {_fmt_dur(_ae)}" + (f" · active {_fmt_dur(_aa)}" if _aa is not None else " · active n/a"))
		if updated_by:
			meta_parts.append(f"by {e(updated_by)}")

		comp_model = str(t.get("completed_model") or "").strip()
		comp_prov = str(t.get("completed_provider") or "").strip()
		tok_total = int(t.get("tokens_total") or 0)
		tok_fresh = t.get("tokens_fresh")
		tok_out = t.get("tokens_output")
		tok_src = str(t.get("tokens_source") or "none")
		tok_usd = float(t.get("tokens_est_usd") or 0.0)
		tok_models = t.get("tokens_models") or {}
		tok_k = int(t.get("tokens_session_tasks") or 0)
		named_m_cnt = len([m for m in tok_models.keys() if m and m != "?"])

		model_pill_html = ""
		contributing = [] if t.get("completed_by") else (t.get("models") or [])	# T84: master-recorded models are not the workers
		if contributing:
			model_pill_html = "".join(f"<span class='pill pill-model'>{e((str(m.get('provider')) + ':' if m.get('provider') else '') + str(m.get('model') or ''))}</span>" for m in contributing)
		if comp_model:
			if not contributing:
				m_label = f"{comp_model} +{named_m_cnt - 1}" if named_m_cnt > 1 else comp_model
				comp_tier = str(t.get("completed_tier") or "")
				by_agent = t.get("completed_by") == "agent"
				if comp_tier:
					m_label += f" [{comp_tier}]"
				if not by_agent:
					m_label += " (master)"
				m_tip_parts = [f"Model: {comp_model}", ("completed by sub-agent" if by_agent else "master (no linked sub-agent)")]
				if comp_tier:
					m_tip_parts.append(f"tier: {comp_tier}")
				ag_t = t.get("completed_agent_tiers") or {}
				if len(ag_t) > 1:
					m_tip_parts.append("agent models: " + ", ".join(f"{m} [{v or '?'}]" for m, v in ag_t.items()))
				if comp_prov:
					m_tip_parts.append(f"provider: {comp_prov}")
				if named_m_cnt > 1:
					m_tip_parts.append("models: " + ", ".join(f"{m} ({_fmt_k(v)})" for m, v in sorted(tok_models.items(), key=lambda kv: -kv[1]) if m != "?"))
				flag = " style='border-color:#d29922;color:#d29922;font-weight:600'" if comp_tier in ("top", "deep") else ""
				model_pill_html += f"<span class='pill pill-model'{flag} title='{e(' · '.join(m_tip_parts))}'>{e(m_label)}</span>"
		quality_pill = f"<span class='pill'>Q: {e(str(t['quality']))}/5</span>" if t.get("quality") is not None else ""
		complexity_pill = f"<span class='pill'>{e(str(t['complexity']).replace('_', ' '))}</span>" if t.get("complexity") else ""

		ov_prov = str(t.get("override_provider") or "").strip()
		ov_model = str(t.get("override_model") or "").strip()
		override_pill_html = ""
		if (ov_prov or ov_model) and state != "done":
			ov_lbl = " / ".join(x for x in (ov_prov, ov_model) if x)
			override_pill_html = (
				f"<span class='pill pill-override' title='Explicit provider/model override: {e(ov_lbl)}'>"
				f"Override: {e(ov_lbl)}</span>"
			)

		if tok_total > 0:
			is_est = tok_src in ("session", "session-share")
			tok_prefix = "~" if is_est else ""
			tok_disp = f"{tok_prefix}{_fmt_k(tok_total)} tok"
			if tok_usd >= 0.005:
				tok_disp += f" (~${tok_usd:.2f})"
			tok_tip = [f"Total: {tok_prefix}{tok_total:,} tokens"]
			if tok_fresh is not None:
				tok_tip.append(f"fresh: {int(tok_fresh):,}")
			if tok_out is not None:
				tok_tip.append(f"output: {int(tok_out):,}")
			if tok_src == "ledger":
				tok_tip.append("source: recorded in ledger")
			elif tok_src == "session":
				tok_tip.append("source: completing session")
			elif tok_src == "session-share":
				tok_tip.append(f"source: 1/{tok_k} share of session {t.get('completed_session') or ''}".strip())
			src_tag = f" (1/{tok_k} sess)" if tok_src == "session-share" else (" (sess)" if tok_src == "session" else "")
			meta_parts.append(f"<span class='task-tok-chip' title='{e(' · '.join(tok_tip))}'><b>{e(tok_disp)}</b>{e(src_tag)}</span>")

		note_html = f"<div class='task-note muted'>{e(note)}</div>" if note else ""
		bar_w = pct
		action_btns_html = ""
		if closable and state != "done":
			next_imp_map = {"low": "medium", "medium": "high", "high": "critical", "critical": "critical"}
			next_imp = next_imp_map.get(imp, "high")
			start_dis = " disabled" if state == "in_progress" else ""
			start_title = (
				f"Task T{tid} is already in progress"
				if state == "in_progress"
				else f"Start task T{tid} now (marks in_progress and triggers master)"
			)
			prio_dis = " disabled" if imp == "critical" else ""
			prio_title = (
				f"Task T{tid} is already CRITICAL (max priority)"
				if imp == "critical"
				else f"Prioritize task T{tid} ({imp.upper()} -> {next_imp.upper()})"
			)
			pause_btn = (
				f"<button type='button' class='item-prio-btn' data-resume-task='{e(str(tid))}' title='Resume task T{e(str(tid))}' "
				f"aria-label='Resume task T{e(str(tid))}'>Resume</button>"
				if state in ("paused", "prerelease") else
				f"<button type='button' class='item-prio-btn' data-pause-task='{e(str(tid))}' title='Pause task T{e(str(tid))}' "
				f"aria-label='Pause task T{e(str(tid))}'>Pause</button>"
			)
			action_btns_html = (
				f"<button type='button' class='item-start-btn' data-start-task='{e(str(tid))}'{start_dis} "
				f"title='{e(start_title)}' aria-label='Start task T{e(str(tid))}'>Start</button>"
				f"<button type='button' class='item-prio-btn' data-prio-task='{e(str(tid))}'{prio_dis} "
				f"title='{e(prio_title)}' aria-label='Prioritize task T{e(str(tid))}'>Prioritize</button>"
				f"{pause_btn}"
				f"<button type='button' class='item-close-btn' data-close-kind='task' data-close-id='{e(str(tid))}' "
				f"title='Close task T{e(str(tid))}' aria-label='Close task T{e(str(tid))}'>Close</button>"
			)
			if t.get("editable"):
				action_btns_html += f"<button type='button' class='item-prio-btn' data-edit-task='{e(str(tid))}' aria-label='Edit task T{e(str(tid))}'>Edit</button>"
		elif resettable and state == "done":
			action_btns_html = f"<button type='button' class='item-prio-btn' data-reset-task='{e(str(tid))}' aria-label='Reset task T{e(str(tid))}' title='Reopen this task'>Reset</button>"
		items.append(
			f"<div class='task-item clickable' role='button' tabindex='0' data-kind='task' data-state='{e(state)}' data-project='{e(project)}' data-id='{e(str(tid))}' title='Click for task details'>"
			f"<div class='task-head'><span class='task-title'><b>T{e(str(tid))}</b> · {e(title)}</span>"
			f"<span class='pill-group'>{override_pill_html}{model_pill_html}{quality_pill}{complexity_pill}<span class='pill imp-{e(imp)}'>{e(imp_label)}</span><span class='pill pill-{e(state)}'>{e(state_label)}</span>{action_btns_html}</span></div>"
			f"<div class='meter'><div id='task-progress-bar-{e(str(tid))}' class='{bar_cls}' style='width:{bar_w}%'></div></div>"
			f"<div class='task-meta muted'>{' · '.join(meta_parts)}</div>"
			f"{note_html}"
			f"</div>"
		)
	return "".join(items)


def _render_question_cards(questions_detail, fallback_open_questions, e, closable=False):
	"""HTML of the open-question cards; each card carries `data-project` (and the label in its meta line) for the project filter."""
	if not questions_detail:
		if not fallback_open_questions:
			return "<p class='muted'>No open questions</p>"
		return "<ul>" + "".join(f"<li>{e(q)}</li>" for q in fallback_open_questions) + "</ul>"

	items = []
	for q in questions_detail:
		qid = q.get("id", "")
		title = q.get("title") or ""
		status = (q.get("status") or "open").strip()
		st_cls = "blocked" if "asked" in status.lower() else "idle"
		default_txt = q.get("default") or ""
		project = q.get("project") or ""
		meta = [f"Asked {q['asked']}"] if q.get("asked") else []
		if project:
			meta.append(project)
		if default_txt:
			meta.append(f"Default: {default_txt[:60]}")
		chips = "".join(
			f"<span class='clickable task-chip' role='button' tabindex='0' data-kind='task' data-id='{e(str(t))}' title='Open task T{e(str(t))}'>T{e(str(t))}</span>"
			for t in (q.get("tasks") or []))
		meta_html = (f"<div class='task-meta muted'>{' · '.join(e(x) for x in meta)}" + (f" {chips}" if chips else "") + "</div>") if (meta or chips) else ""
		close_btn_html = (
			f"<button type='button' class='item-close-btn' data-close-kind='question' data-close-id='{e(str(qid))}' "
			f"title='Close question Q{e(str(qid))}' aria-label='Close question Q{e(str(qid))}'>Close</button>"
			if closable else ""
		)
		items.append(
			f"<div class='task-item clickable' role='button' tabindex='0' data-kind='question' data-project='{e(project)}' data-id='{e(str(qid))}' title='Click for question details'>"
			f"<div class='task-head'><span class='task-title'><b>Q{e(str(qid))}</b> · {e(title)}</span>"
			f"<span class='pill-group'><span class='pill pill-{st_cls}'>{e(status.upper())}</span>{close_btn_html}</span></div>"
			f"{meta_html}"
			f"</div>"
		)
	return "".join(items)


def _safe_json_for_script(obj):
	"""Serialize `obj` to JSON that is safe to embed in an HTML script element (`<` and the Unicode line separators escaped)."""
	# 10.8.1: escape every "<" (valid JSON \u003c): "</script>" and "<!--<script" (script-data-double-escaped state) cannot occur;
	# U+2028/U+2029 are escaped as well (line terminators in older JS parsers)
	return (json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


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
		return "<span class='muted'>Ollama model probe unavailable</span>"
	reason = ""
	if pc.get("id") == "gpt":
		reason = "no models listed by Codex" if pc.get("model_discovery") == "empty" else "Codex model probe unavailable"
	if pc.get("id") == "opencode" and pc.get("selected_model"):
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


def render_html(snap, auto_refresh=True, server_id=None):
	"""Render the complete dashboard page for the snapshot `snap`; `server_id` enables the restart/shutdown buttons of the live server."""
	restart_button = (f'<button type="button" id="smk-restart" class="reset-btn" data-server="{html.escape(server_id)}" '
	                  'title="Restart the dashboard server with the latest code on disk">Restart</button>'
	                  f'<button type="button" id="smk-shutdown" class="reset-btn" data-server="{html.escape(server_id)}" '
	                  'title="Stop the dashboard server">Shutdown</button>') if server_id else ""
	e = html.escape
	_fav_raw, fav_mime, fav_uri = _load_favicon()
	ctx = snap["context"]
	tot = snap["totals"]
	pct = min(100, int(ctx["last_tokens"] * 100 / max(ctx["hard"], 1)))
	bar_cls = "danger" if ctx["last_tokens"] >= ctx["hard"] else ("warn" if ctx["last_tokens"] >= ctx["soft"] else "ok")
	m = snap["master"]
	ctx_started = e(ctx.get("start") or "—")
	ctx_span = e(_fmt_dur(ctx.get("duration_s")))
	timing_title = ("Session span is the first-to-last recorded event and may include idle gaps. "
	                "Active time sums recorded turns through the last event. Estimates count gaps of five minutes or less. "
	                "A dash means insufficient timing data.")

	prov_rows = "".join(
		f"<tr class='data-row' data-prov='{e(p)}' data-sessions='{v['sessions']}' data-fresh='{v['fresh']}' data-total-in='{v['total_in']}' data-usd='{v['est_usd']:.6f}'><td>{e(p)}</td><td>{v['sessions']}</td><td>{_fmt_k(v['fresh'])}</td><td>{_fmt_k(v['total_in'])}</td><td>${v['est_usd']:.2f}</td></tr>"
		for p, v in sorted(snap["by_provider"].items())
	) or "<tr><td colspan='5'>No transcript data yet</td></tr>"

	max_act = max([v for _, v in snap["by_activity"]] + [1])
	act_rows = "".join(
		f"<div class='bar-row'><span class='lbl'>{e(k)}</span>"
		f"<div class='bar-wrap'><div class='bar' style='width:{max(2, int(v * 100 / max_act))}%'></div></div>"
		f"<span class='val'>{_fmt_k(v)}</span></div>"
		for k, v in snap["by_activity"]
	) or "<p class='muted'>No activity stats recorded yet.</p>"

	sub_ctxs = ctx.get("subagents") or []
	if sub_ctxs:
		sub_rows = []
		for sc in sub_ctxs:
			sc_pct = min(100, max(0, int(sc.get("pct") or 0)))
			sc_cap = int(sc.get("cap") or 150000)
			sc_soft = int(sc.get("soft") or int(sc_cap * 0.75))
			sc_last = int(sc.get("last_tokens") or 0)
			sc_peak = int(sc.get("peak_tokens") or sc_last)
			sc_cls = "danger" if sc_last >= sc_cap else ("warn" if sc_last >= sc_soft else "ok")
			sc_st = (sc.get("state") or "RECORDED").upper()
			sc_pill = "in_progress" if sc_st == "RUNNING" else "idle"
			sc_started = e(sc.get("start") or "—")
			sc_span = e(_fmt_dur(sc.get("duration_s")))
			sc_meta = " · ".join(x for x in (sc.get("provider"), sc.get("model")) if x)
			if not sc.get("model"):
				sc_meta += " · model unrecorded"
				if sc.get("requested_model"):
					sc_meta += f" (requested {sc['requested_model']})"
			if sc.get("effort"):
				sc_meta += f" · effort {sc['effort']}"
			if sc.get("inbox_unread"):
				sc_meta += f" · Inbox: {int(sc['inbox_unread'])} unread"
			peak_note = f" (peak {_fmt_k(sc_peak)})" if sc_peak > sc_last else ""
			sc_meta_html = f' <span class="muted">{e(sc_meta)}</span>' if sc_meta else ""
			sub_rows.append(
				f"<div class='subctx-row clickable' role='button' tabindex='0' data-kind='agent' data-id='{e(sc.get('name') or 'agent')}' "
				f"data-state='{e(sc_st)}' title='Click for recent output'>"
				f"<div class='subctx-head'><span><b>{e(sc.get('name') or 'agent')}</b>"
				f"{sc_meta_html}</span>"
				f"<span><span class='muted'>{_fmt_k(sc_last)} / {_fmt_k(sc_cap)}{peak_note}</span> "
				f"<span class='pill pill-{sc_pill}'>{e(sc_st)}</span></span></div>"
				f"<div class='muted' title='{e(timing_title)}'>Started {sc_started} · Session span {sc_span} · Active {_active_time(sc)}</div>"
				f"<div class='meter meter-sm'><div class='{sc_cls}' style='width:{max(2, sc_pct) if sc_last else 0}%'></div></div>"
				f"</div>"
			)
		subctx_html = f"<div class='subctx-wrap'><div class='subctx-title muted'>Subagents ({len(sub_ctxs)})</div>{''.join(sub_rows)}</div>"
	else:
		subctx_html = "<div class='subctx-wrap muted' style='font-size:11px'>No running subagents</div>"
	tuning_html = _context_tuning_html(ctx.get("tuning"), ctx.get("model") or "")

	# 10.9.0: the filter lists the projects of open tasks, completed tasks and open questions
	task_projects = {t.get("project") or "" for t in (snap.get("tasks_detail") or []) + (snap.get("recent_done_tasks") or [])
	                 + (snap.get("questions_detail") or [])}
	project_options = "".join(f'<option value="p:{e(name)}">{e(name or "Unassigned")}</option>'
	                          for name in sorted(task_projects, key=str.casefold))
	task_html = f"<div class='tasks-open-list'>{_render_task_cards(snap.get('tasks_detail') or [], snap['open_tasks'], e, closable=bool(auto_refresh))}</div>"
	chart_provider_select_html, chart_upper_range_select_html, chart_upper_html = _render_token_chart_ranges(snap.get("token_usage_30d_by_provider") or {}, e, "upper", "24h", include_provider_select=True)
	_, chart_lower_range_select_html, chart_lower_html = _render_token_chart_ranges(snap.get("token_usage_30d_by_provider") or {}, e, "lower", "weekly")
	recent_done = snap.get("recent_done_tasks") or []
	if recent_done:
		done_cards = _render_task_cards(recent_done, [], e, resettable=bool(auto_refresh))
		open_attr = " open" if not snap["open_tasks"] else ""
		task_html += (
			f"<details class='tasks-recent-details' data-details-id='tasks-recent'{open_attr} style='margin-top:12px'>"
			f"<summary class='muted tasks-recent-summary' style='cursor:pointer;font-size:12px'>Recently Completed ({len(recent_done)})</summary>"
			f"<div class='tasks-recent-list' style='margin-top:8px'>{done_cards}</div></details>"
		)
	q_html = _render_question_cards(snap.get("questions_detail") or [], snap["open_questions"], e, closable=bool(auto_refresh))
	improvement_notes_html = _render_improvement_notes(snap.get("improvement_notes_detail") or [], e, interactive=bool(server_id))
	try:
		task_cats = list(M._submod("ledger").T_CATEGORIES)
	except Exception:
		task_cats = list(M.CONFIG.get("task_categories") or ("code", "ui", "test", "docs", "ops", "kit"))
	embedded_data = _safe_json_for_script({
		"activity_ranges": snap.get("activity_ranges") or {"": {"all": snap["by_activity"]}},
		"project": snap.get("project", ""),
		"project_key": hashlib.sha256(os.fsencode(os.path.realpath(M.PROJECT))).hexdigest()[:20],
		"tasks": (snap.get("tasks_detail") or []) + recent_done,
		"questions": snap.get("questions_detail") or [],
		"master": snap.get("master") or {},
		"general_settings": snap.get("general_settings") or {},
		"sqlite": snap.get("sqlite") or {},
		"has_task_progress": bool(TP is not None),
		"task_categories": task_cats,
		"auto_refresh": bool(auto_refresh),
		"refresh_seconds": int(snap.get("refresh_seconds") or 5),
	})
	gs = snap.get("general_settings") or _read_general_settings(m.get("provider"))
	gs_disabled = "" if auto_refresh else " disabled"
	gs_rows = []
	for pc in gs.get("providers_catalog") or []:
		chk = " checked" if pc.get("enabled") else ""
		master_pill = "<span class='pill pill-in_progress'>MASTER</span>" if pc.get("is_master") else ""
		avail_pill = "<span class='pill pill-done'>AVAILABLE</span>" if pc.get("detected") else "<span class='pill pill-idle'>NOT DETECTED</span>"
		q = pc.get("quota") or {}
		q_st = q.get("status") or "unknown"
		q_rem = q.get("remaining_pct")
		q_win = q.get("window") or ""
		q_plan = q.get("plan") or ""
		q_wins = q.get("windows") or []
		q_rec = q.get("recovered_note") or ""
		u24 = int(q.get("used_24h_tokens") or 0)
		u7 = int(q.get("used_7d_tokens") or 0)
		usd24 = float(q.get("used_24h_usd") or 0.0)
		usd7 = float(q.get("used_7d_usd") or 0.0)
		is_active = bool(pc.get("is_master") or pc.get("enabled") or pc.get("detected") or (q_rem is not None) or (u7 > 0))
		if q_rem is not None:
			used_pct = round(max(0.0, min(100.0, 100.0 - float(q_rem))), 1)
			bar_w = max(2.0, used_pct) if used_pct > 0 else 0
			bar_cls_q = "danger" if q_st == "exhausted" else ("warn" if q_st == "low" else "ok")
			if q_st == "exhausted":
				q_lbl = f"EXHAUSTED ({used_pct:.0f}% used)"
				quota_pill = f"<span class='pill pill-failed' title='{e(q.get('detail') or '')}'>{e(q_lbl)}</span>"
			elif q_st == "low":
				q_lbl = f"LOW ({used_pct:.0f}% used)"
				quota_pill = f"<span class='pill pill-blocked' title='{e(q.get('detail') or '')}'>{e(q_lbl)}</span>"
			else:
				q_lbl = f"{used_pct:.0f}% used"
				quota_pill = f"<span class='pill pill-done' title='{e(q.get('detail') or '')}'>{e(q_lbl)}</span>"
			q_meta = [f"<b>{used_pct:.0f}%</b> used · <b>{float(q_rem):.0f}%</b> left"]
			if len(q_wins) > 1:
				q_meta.append(" / ".join(f"{e(w.get('window') or '')}: {float(w.get('used_pct') or 0):.0f}%" for w in q_wins))
			elif q_win:
				q_meta.append(f"Window: {e(q_win)}")
			if q_plan:
				q_meta.append(f"Plan: {e(q_plan)}")
			if q.get("resets_at"):
				q_meta.append(f"Resets: {e(q['resets_at'])}")
			if u7 > 0:
				q_meta.append(f"7d: {_fmt_k(u7)} (${usd7:.2f})")
			if q.get("source"):
				q_meta.append(e(q["source"]))
		else:
			bar_w = 0
			bar_cls_q = "idle"
			q_lbl = f"7d: {_fmt_k(u7)}" if u7 > 0 else "NO LIMIT SET"
			quota_pill = f"<span class='pill pill-idle' title='{e(q.get('detail') or 'No quota signal')}'>{e(q_lbl)}</span>"
			q_meta = [f"24h: {_fmt_k(u24)} (${usd24:.2f})", f"7d: {_fmt_k(u7)} (${usd7:.2f})"]
			if q.get("source") in (None, "", "none", "local-stats"):
				q_meta.append("No local quota source (plan limit unknown; usage from session ledgers)")
			if q_rec:
				q_meta.append(e(q_rec))
		quota_btn = (
			f"<button type='button' class='gs-quota-btn' data-gs-quota-prov='{e(pc['id'])}' "
			f"title='Set or clear used/remaining quota for {e(pc['label'])}'>Set Quota</button>"
			if auto_refresh else ""
		)
		p_instr = str(pc.get("instructions") or "").strip()
		p_complexity = str(pc.get("complexity") or "")
		has_rules = bool(p_instr or p_complexity)
		tiers_btn = (
			f"<button type='button' class='gs-quota-btn' data-gs-tiers-prov='{e(pc['id'])}' "
			f"title='Configure model tiers for {e(pc['label'])}'>Model Tiers</button>"
			if auto_refresh else ""
		)
		rules_btn = (
			f"<button type='button' class='gs-quota-btn gs-rules-btn{' active' if has_rules else ''}' "
			f"data-gs-rules-button='{e(pc['id'])}' "
			f"title='Configure limits and instructions for {e(pc['label'])}'>Rules</button>"
			if auto_refresh else ""
		)
		rule_parts = []
		if p_complexity:
			rule_parts.append(f"<span class='gs-cplx-chip'>Complexity: {e(_COMPLEXITY_LABELS.get(p_complexity, p_complexity))}</span>")
		if p_instr:
			short_instr = p_instr if len(p_instr) <= 90 else (p_instr[:87] + "...")
			rule_parts.append(f"<span class='gs-rule-note' title='{e(p_instr)}'>&ldquo;{e(short_instr)}&rdquo;</span>")
		rules_line = (
			f"<span class='gs-prov-rules' data-gs-rules-prov='{e(pc['id'])}'>{''.join(rule_parts)}</span>"
			if rule_parts else
			f"<span class='gs-prov-rules muted' data-gs-rules-prov='{e(pc['id'])}' style='display:none'></span>"
		)
		models_html = _render_provider_model_availability(pc, e)
		quota_bar_html = (
			f"<div class='gs-quota-meter'><div class='meter'><div class='{bar_cls_q}' style='width:{bar_w}%'></div></div>"
			f"<div class='gs-quota-meta muted'>{' · '.join(q_meta)}</div></div>"
		)
		st_row = next((x for x in (snap.get("provider_self_test") or {}).get("providers", []) if x.get("id") == pc.get("id")), None)
		self_test_line = ""
		if st_row:
			st_txt = "OK" if st_row.get("status") == "OK" else "; ".join(
				f"{g} missing, note {st_row.get('notes', {}).get(g, '?')}" for g in st_row.get("gaps", []))
			self_test_line = f"<div class='gs-prov-models muted' data-self-test='{e(st_row.get('status') or '')}'>self-test: {e(st_txt)}</div>"
		quality = pc.get("quality_summary") or {}
		quality_line = ""
		if quality.get("count"):
			avg = quality.get("avg_quality")
			conf = quality.get("latest_confidence") or "unknown"
			note = (quality.get("confidence_notes") or [""])[-1]
			quality_line = f"<div class='gs-prov-models muted'>Quality: {e(f'{avg:.1f}/5' if avg is not None else 'unrated')} · {int(quality['count'])} tasks · confidence {e(conf)}{(' — ' + e(note)) if note else ''}</div>"
		gs_rows.append(
			f"<div class='gs-prov-row' data-gs-active='{'1' if is_active else '0'}' data-gs-prov-row='{e(pc['id'])}'>"
			f"<input type='checkbox' id='smk-gs-cb-{e(pc['id'])}' name='gs_prov_{e(pc['id'])}' data-gs-prov='{e(pc['id'])}'{chk}{gs_disabled}>"
			f"<label class='gs-prov-info' for='smk-gs-cb-{e(pc['id'])}'><span class='gs-prov-head'><b>{e(pc['label'])}</b>"
			f"<span class='pill-group'>{master_pill}{avail_pill}{quota_pill}{tiers_btn}{rules_btn}{quota_btn}</span></span>"
			f"<span class='gs-prov-models muted'>{models_html}</span>"
			f"{quality_line}"
			f"{self_test_line}"
			f"{quota_bar_html}"
			f"{rules_line}</label></div>"
		)
	gs_prov_html = "".join(gs_rows)
	gs_enabled_labels = [pc["label"] for pc in (gs.get("providers_catalog") or []) if pc.get("enabled")]
	gs_warn_list = gs.get("quota_warnings") or []
	gs_warn_suffix = (" · ⚠ " + "; ".join(gs_warn_list)) if gs_warn_list else ""
	if gs.get("cross_provider_allowed"):
		gs_policy_cls = "gs-policy multi" + (" warn" if gs_warn_list else "")
		gs_policy_txt = f"Multi-provider enabled: master session can use models from {', '.join(gs_enabled_labels)}.{gs_warn_suffix}"
	else:
		gs_policy_cls = "gs-policy" + (" warn" if gs_warn_list else "")
		gs_policy_txt = f"Master provider only (default): using models from {', '.join(gs_enabled_labels) or gs.get('master_provider', 'master')}.{gs_warn_suffix}"
	qt = gs.get("quota_thresholds") or {"warn_below_pct": 20, "block_below_pct": 5, "skip_exhausted": True}
	qt_skip_chk = " checked" if qt.get("skip_exhausted", True) else ""
	gs_quota_cfg_html = (
		f"<div class='gs-quota-cfg'>"
		f"<label>Warn &le; <input id='smk-gs-warn-pct' type='number' min='0' max='100' step='1' value='{int(round(float(qt.get('warn_below_pct', 20))))}'{gs_disabled}>%</label>"
		f"<label>Skip &le; <input id='smk-gs-block-pct' type='number' min='0' max='100' step='1' value='{int(round(float(qt.get('block_below_pct', 5))))}'{gs_disabled}>%</label>"
		f"<label><input id='smk-gs-skip-ex' type='checkbox'{qt_skip_chk}{gs_disabled}> Auto-skip exhausted</label>"
		f"</div>"
	)
	gs_deleg_instr = str(gs.get("delegation_instructions") or "")
	gs_instr_save_btn = (
		"<button type='button' id='smk-gs-instr-save' class='gs-quota-btn'>Save instructions</button>"
		if auto_refresh else ""
	)
	gs_instr_html = (
		f"<div class='gs-instr-box'>"
		f"<div class='gs-instr-head'><label for='smk-gs-deleg-instr'>Sub-agent delegation instructions</label>{gs_instr_save_btn}</div>"
		f"<textarea id='smk-gs-deleg-instr' class='gs-instr-input' rows='2' maxlength='{_MAX_INSTRUCTIONS_LEN}' "
		f"placeholder='Optional free-text routing guidance (e.g. use GPT for backend coding/tests, Gemini for doc/image work)...'{gs_disabled}>{e(gs_deleg_instr)}</textarea>"
		f"</div>"
	)
	gs_reset_html = (
		"<div class='gs-actions'><button type='button' id='smk-gs-defaults' class='reset-btn' title='Apply default complexity &amp; instructions to enabled non-master providers'>Load default rules</button>"
		"<button type='button' id='smk-gs-reset' class='reset-btn'>Default (master only)</button>"
		"<span id='smk-gs-status' class='q-status'></span></div>"
		if auto_refresh else ""
	)
	add_task_btn_html = (
		'<button type="button" id="smk-add-task-btn" class="btn-add-task" '
		'title="Submit a new task for the master session to process &amp; decide">+ Add Task</button>'
		if auto_refresh else ""
	)
	fence_badge_html = f" · fence #{m['fence_token']}" if m.get("fence_token") else ""
	inbox_unread = int(m.get("inbox_unread") or 0)
	inbox_badge_html = (
		f" · <span style='color:var(--accent)'>Inbox: <b>{inbox_unread}</b> unread</span>"
		if inbox_unread else ""
	)
	proc_rows = "".join(
		f"<tr class='data-row' data-state='{e((p['state'] or '').upper())}'><td>{e(p['kind'])}</td><td>{e(p['name'])}</td><td>{e(p['state'])}</td><td>{e(str(p.get('what') or '')[:80])}</td></tr>"
		for p in snap["procs"]
	) or "<tr><td colspan='4' class='muted'>No active processes or agents</td></tr>"
	lock_rows = "".join(
		f"<li class='data-row'><code>{e(fp)}</code> — {e(info.get('owner', ''))} (pid {e(str(info.get('pid', '')))})</li>"
		for fp, info in sorted((snap.get("file_locks") or {}).items())
	) or "<li class='muted'>No active file locks</li>"

	win = snap.get("usage_windows") or {}
	w_day = win.get("daily") or {}
	w_week = win.get("weekly") or {}

	tg_rows = "".join(
		f"<tr class='data-row' data-group='{e(r['group'])}' data-daily='{r['daily_tokens']}' data-weekly='{r['weekly_tokens']}'><td>{e(r['group'])}</td><td>{r['open']} / {r['done']}</td>"
		f"<td>{_fmt_k(r['daily_tokens'])}</td><td>{_fmt_k(r['weekly_tokens'])}</td></tr>"
		for r in (snap.get("tokens_by_task_group") or [])
	) or "<tr><td colspan='4' class='muted'>No task group data yet</td></tr>"

	agent_rows = "".join(
		f"<tr class='data-row' data-agent='{e(r['agent'])}' data-daily='{r['daily_tokens']}' data-weekly='{r['weekly_tokens']}'><td>{e(r['agent'])}</td><td class='muted'>{e(r['model'] or '—')}</td>"
		f"<td>{_fmt_k(r['daily_tokens'])}</td><td>{_fmt_k(r['weekly_tokens'])}</td></tr>"
		for r in (snap.get("tokens_by_agent") or [])
	) or "<tr><td colspan='4' class='muted'>No agent token usage yet</td></tr>"

	sq = snap.get("sqlite") or {}
	savings = snap.get("guard_savings") or {}
	potential = _fmt_k(savings["potential_tokens"]) if savings.get("estimated") else "—"
	price = "$%.6f" % savings["potential_usd"] if savings.get("potential_usd") is not None else "—"
	savings_note = _savings_note(savings)
	sq_dbs = sq.get("dbs") or []
	if sq.get("avg_query_ms") is not None:
		sq_q_kpi = _fmt_ms(sq["avg_query_ms"])
		sq_q_sub = f"p95 {_fmt_ms(sq.get('p95_query_ms'))} · {sq.get('total_queries', 0)} queries"
	else:
		sq_q_kpi = _fmt_ms(sq.get("avg_probe_ms"))
		sq_q_sub = "read probe · 0 CLI queries"
	sq_wal_sub = f"WAL {_fmt_bytes(sq.get('total_wal_bytes', 0))}" if sq.get("total_wal_bytes") else f"{sq.get('db_count', 0)} DBs"
	sq_rows = []
	for db in sq_dbs:
		st_val = db.get("status") or "ok"
		st_cls = "pill-failed" if st_val == "error" else ("pill-blocked" if st_val == "warn" else "pill-done")
		if db.get("avg_query_ms") is not None:
			q_cell = f"<b>{_fmt_ms(db['avg_query_ms'])}</b> <span class='muted'>({db['query_count']})</span>"
			sort_ms = float(db["avg_query_ms"])
		else:
			q_cell = f"<span class='muted'>probe</span> {_fmt_ms(db.get('probe_avg_ms'))}"
			sort_ms = float(db.get("probe_avg_ms") or 0.0)
		wal_note = f" <span class='muted'>+{_fmt_bytes(db['wal_bytes'])} WAL</span>" if db.get("wal_bytes") else ""
		jm = (db.get("journal_mode") or "?").upper()
		frag_txt = f"{db.get('wasted_pct', 0):.1f}%"
		sq_rows.append(
			f"<tr class='data-row clickable sq-db-row' data-kind='sqlite' data-id='{e(db['name'])}' "
			f"data-db='{e(db['name'])}' data-bytes='{int(db.get('total_bytes') or 0)}' "
			f"data-avg-ms='{sort_ms:.4f}' data-queries='{int(db.get('query_count') or 0)}' "
			f"data-rows='{int(db.get('total_rows') or 0)}' data-wasted='{float(db.get('wasted_pct') or 0.0):.2f}' "
			f"tabindex='0' role='button' title='Click for tables, PRAGMA, and query details'>"
			f"<td><code>{e(db['name'])}</code></td>"
			f"<td>{_fmt_bytes(db.get('total_bytes', 0))}{wal_note}</td>"
			f"<td>{q_cell}</td>"
			f"<td>{_fmt_k(db.get('total_rows', 0))} <span class='muted'>({db.get('table_count', 0)}t)</span></td>"
			f"<td><span class='pill {st_cls}'>{e(jm)}</span> <span class='muted'>{frag_txt}</span></td>"
			f"</tr>"
		)
	sq_table_rows = "".join(sq_rows) or "<tr><td colspan='5' class='muted'>No SQLite databases found in state dir</td></tr>"
	sq_err_html = (
		f" · <span style='color:var(--danger)'>Errors: <b>{sq.get('total_errors', 0)}</b></span>"
		if sq.get("total_errors") else ""
	)
	sq_summary_line = (
		f"<div class='muted sq-details-line' style='margin-top:6px'>"
		f"Tables: <b>{sq.get('total_tables', 0)}</b> · Indexes: <b>{sq.get('total_indexes', 0)}</b> · "
		f"Freelist: <b>{_fmt_bytes(sq.get('total_wasted_bytes', 0))}</b> ({sq.get('wasted_pct', 0):.1f}%) · "
		f"Avg probe: <b>{_fmt_ms(sq.get('avg_probe_ms'))}</b>{sq_err_html}</div>"
	)
	rag_tools = (("doc-search", "Docs RAG (CLI)"), ("doc-search via MCP", "Docs RAG (MCP)"),
	             ("code-search", "Code RAG (CLI)"), ("code-search via MCP", "Code RAG (MCP)"))
	rag_rows = []
	index_rows = []
	for tool, label in rag_tools:
		metric = (sq.get("rag_reads") or {}).get(tool) or {}
		count = int(metric.get("read_count") or 0)
		if count:
			yield_html = f"{float(metric.get('yield_pct') or 0.0):.1f}%"
			avg_html = _fmt_ms(metric.get("avg_command_ms"))
		else:
			yield_html = avg_html = "—"
		rag_rows.append(
			f"<tr><td>{label}</td><td>{count}</td><td>{int(metric.get('matched_reads') or 0)}</td>"
			f"<td>{int(metric.get('empty_reads') or 0)}</td><td>{yield_html}</td>"
			f"<td>{int(metric.get('result_rows') or 0)}</td><td>{avg_html}</td><td>{_fmt_ms(metric.get('p95_command_ms'))}</td></tr>"
		)
		reuse = metric.get("reuse_pct")
		reuse_html = f"{reuse:.1f}%" if reuse is not None else "—"
		index_rows.append(
			f"<tr><td>{label}</td><td>{metric.get('checks', 0)}</td><td>{metric.get('reused', 0)}</td>"
			f"<td>{metric.get('changed', 0)}</td><td>{metric.get('removed', 0)}</td><td>{reuse_html}</td>"
			f"<td>{e(metric.get('last_check') or '—')}</td><td>{e(metric.get('last_refresh') or '—')}</td></tr>"
		)
	sq_rag_html = (
		"<div class='sq-rag-metrics' style='margin:10px 0'>"
		"<h3 style='margin:0 0 4px'>RAG read yield</h3>"
		f"<div class='muted' style='margin-bottom:6px'>A matched read returned at least one indexed result; this is not SQLite's internal page-cache hit rate. Content-free metrics: {int(sq.get('recorded_metric_rows') or 0)} retained SQLite operations (rolls over to the last 1,000 after 256 KiB).</div>"
		"<table><tr><th>Index</th><th>Read calls</th><th>With results</th><th>Empty</th><th>Yield</th><th>Result rows</th><th>Avg command</th><th>P95 command</th></tr>"
		+ "".join(rag_rows) + "</table>"
		"<h3 style='margin:10px 0 4px'>Index reuse and freshness</h3>"
		"<div class='muted'>Docs checks files on each read. Code checks on index runs. Reuse counts unchanged files across retained checks. A refresh includes additions, edits or removals.</div>"
		"<table><tr><th>Index</th><th>Checks</th><th>Reused</th><th>Reindexed</th><th>Removed</th><th>Reuse</th><th>Last check</th><th>Last refresh</th></tr>"
		+ "".join(index_rows) + "</table></div>"
	)

	return _asset("dashboard.html").format(
		repository_url=e(REPOSITORY_URL),
		css=_asset("dashboard.css"),
		script=_asset("dashboard.js"),
		project=e(snap['project']),
		favicon_type=e(fav_mime.split(';')[0]),
		fav_uri=fav_uri,
		restart_button=restart_button,
		kit_version=e(snap['kit_version']),
		generated_at=e(snap['generated_at']),
		context_provider=e(ctx['provider'] or 'n/a'),
		context_model=e(ctx['model'] or 'n/a'),
		context_tokens=_fmt_k(ctx['last_tokens']),
		context_hard=_fmt_k(ctx['hard']),
		bar_cls=bar_cls,
		pct=pct,
		timing_title=e(timing_title),
		ctx_started=ctx_started,
		ctx_span=ctx_span,
		active_time=_active_time(ctx),
		context_soft=_fmt_k(ctx['soft']),
		master_name=e(m['name']),
		master_state=e((m.get('state') or ('alive' if m['alive'] else 'none')).upper()),
		fence_badge_html=fence_badge_html,
		inbox_badge_html=inbox_badge_html,
		subctx_html=subctx_html,
		tuning_html=tuning_html,
		total_usd=format(tot['est_usd'], '.2f'),
		cache_hit_pct=tot['cache_hit_pct'],
		cache_read=_fmt_k(tot['cache_read']),
		total_input=_fmt_k(tot['total_in']),
		fresh_input=_fmt_k(tot['fresh']),
		rereads=tot['rereads'],
		transcripts=tot['transcripts'],
		cold_cache_line=f"<div class='muted cold-cache-line' style='margin-top:4px;color:var(--warn)'>Cold-cache spikes: <b>{tot.get('cold_cache_spikes', 0)}</b> ({_fmt_k(tot.get('cold_cache_tokens', 0))} fresh)</div>" if tot.get('cold_cache_spikes') else "",
		gs_prov_html=gs_prov_html,
		gs_quota_cfg_html=gs_quota_cfg_html,
		gs_instr_html=gs_instr_html,
		gs_policy_cls=gs_policy_cls,
		gs_policy_txt=e(gs_policy_txt),
		gs_reset_html=gs_reset_html,
		prov_rows=prov_rows,
		chart_upper_range_select_html=chart_upper_range_select_html,
		chart_provider_select_html=chart_provider_select_html,
		chart_upper_html=chart_upper_html,
		chart_lower_range_select_html=chart_lower_range_select_html,
		chart_lower_html=chart_lower_html,
		tg_rows=tg_rows,
		daily_fresh=_fmt_k(w_day.get('fresh', 0)),
		daily_usd=format(w_day.get('est_usd', 0.0), '.2f'),
		weekly_fresh=_fmt_k(w_week.get('fresh', 0)),
		weekly_usd=format(w_week.get('est_usd', 0.0), '.2f'),
		agent_rows=agent_rows,
		act_rows=act_rows,
		open_task_count=len(snap['open_tasks']),
		project_options=project_options,
		add_task_btn_html=add_task_btn_html,
		task_html=task_html,
		question_count=len(snap['open_questions']),
		q_html=q_html,
		note_count=len(snap.get('improvement_notes_detail') or []),
		improvement_notes_html=improvement_notes_html,
		proc_rows=proc_rows,
		lock_rows=lock_rows,
		savings_note=savings_note,
		saved_tokens=_fmt_k(savings.get('tokens_saved', 0)),
		saved_usd=format(savings.get('usd_saved', 0), '.2f'),
		potential=potential,
		price=price,
		estimated_reads=savings.get('estimated', 0),
		repeated_reads=savings.get('reread', 0),
		context_warnings=savings.get('context', 0),
		reading_tips=savings.get('tip', 0),
		db_count=sq.get('db_count', 0),
		sqlite_version=e(sq.get('sqlite_version') or '?'),
		db_bytes=_fmt_bytes(sq.get('total_bytes', 0)),
		sq_wal_sub=sq_wal_sub,
		sq_q_kpi=sq_q_kpi,
		sq_q_sub=sq_q_sub,
		db_rows=_fmt_k(sq.get('total_rows', 0)),
		db_tables=sq.get('total_tables', 0),
		db_wasted_pct=format(sq.get('wasted_pct', 0), '.1f'),
		sq_rag_html=sq_rag_html,
		sq_table_rows=sq_table_rows,
		sq_summary_line=sq_summary_line,
		embedded_data=embedded_data,
	)
