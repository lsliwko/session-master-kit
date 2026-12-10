#!/usr/bin/env python3
"""Zero-dependency local usage & orchestration dashboard for session-master-kit (10.5.0).

Usage:
  python3 -I session-master-kit/dashboard.py [--port 8765]          # run live HTTP dashboard (auto-refresh 5s)
  python3 -I session-master-kit/dashboard.py --once [--html FILE]   # generate standalone HTML snapshot
  python3 -I session-master-kit/dashboard.py --json                 # print live JSON snapshot to stdout
"""
import html
import importlib.util
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KIT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load(name):
	prev = sys.dont_write_bytecode
	sys.dont_write_bytecode = True
	try:
		spec = importlib.util.spec_from_file_location("smk_" + name, os.path.join(KIT_DIR, name + ".py"))
		mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(mod)
		return mod
	finally:
		sys.dont_write_bytecode = prev


M = _load("master")
P = M.P


def collect_snapshot():
	"""Assemble live project snapshot from master.json, procs.json, ledger.jsonl, file-locks.json, and session-stats.jsonl."""
	lock = M.read_lock() or {}
	master_alive = M.alive(lock.get("pid")) if lock.get("pid") else False
	procs = []
	for e in M.read_procs():
		if e.get("archived"):
			continue
		st = M.agent_state(e) if e.get("kind") == "agent" else ("RUNNING" if M.proc_alive(e) else "DONE")
		procs.append({
			"kind": e.get("kind", "proc"),
			"name": e.get("agent") or str(e.get("pid") or ""),
			"owner": e.get("owner") or "",
			"state": st,
			"what": e.get("what") or "",
			"status": e.get("status") or "",
		})

	open_tasks, open_questions = [], []
	try:
		_, opn_t, _ = M.t_load()
		for block in opn_t:
			first = block.splitlines()[0] if block else ""
			open_tasks.append(first.replace("### ", "", 1))
	except Exception:
		pass
	try:
		_, opn_q, _ = M.q_load()
		for block in opn_q:
			first = block.splitlines()[0] if block else ""
			open_questions.append(first.replace("### ", "", 1))
	except Exception:
		pass

	stats_rows = M._jsonl(os.path.join(M.STATE, "session-stats.jsonl"))
	pricing = M.CONFIG.get("pricing")
	total_in = sum(int(r.get("total_in") or 0) for r in stats_rows)
	cache_read = sum(int(r.get("cache_read") or 0) for r in stats_rows)
	total_fresh = sum(int(r.get("fresh") or 0) for r in stats_rows)
	est_usd = sum(P.estimate_usd(r, pricing) for r in stats_rows)
	rereads = sum(max(int(c) - 1, 0) for r in stats_rows for c in (r.get("reread") or {}).values())

	by_provider = {}
	by_activity = {}
	latest_ctx = 0
	latest_model = ""
	latest_prov = ""
	for r in stats_rows:
		prov = r.get("provider") or "claude"
		bp = by_provider.setdefault(prov, {"sessions": 0, "fresh": 0, "total_in": 0, "est_usd": 0.0})
		bp["sessions"] += 1
		bp["fresh"] += int(r.get("fresh") or 0)
		bp["total_in"] += int(r.get("total_in") or 0)
		bp["est_usd"] += P.estimate_usd(r, pricing)
		for act, av in (r.get("activities") or {}).items():
			by_activity[act] = by_activity.get(act, 0) + int(av.get("cost_weight") or 0)
		if r.get("kind") == "session":
			latest_ctx = int(r.get("last_context") or r.get("peak_context") or latest_ctx)
			latest_model = r.get("model") or latest_model
			latest_prov = prov

	mc = M.CONFIG.get("main_context") if isinstance(M.CONFIG.get("main_context"), dict) else {}
	lim = P.resolve_provider_limits(mc, defaults={"soft": 200000, "hard": 300000})
	file_locks = M.read_file_locks(prune=True) if hasattr(M, "read_file_locks") else {}

	return {
		"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
		"project": os.path.basename(M.PROJECT),
		"kit_version": M.kit_version(),
		"master": {
			"name": lock.get("name") or "(none)",
			"pid": lock.get("pid"),
			"provider": lock.get("provider") or "",
			"alive": master_alive,
			"since": lock.get("since") or "",
		},
		"context": {
			"last_tokens": latest_ctx,
			"soft": int(lim.get("soft", 200000)),
			"hard": int(lim.get("hard", 300000)),
			"model": latest_model,
			"provider": latest_prov,
		},
		"totals": {
			"transcripts": len(stats_rows),
			"total_in": total_in,
			"cache_read": cache_read,
			"cache_hit_pct": round(cache_read * 100.0 / total_in, 1) if total_in else 0.0,
			"fresh": total_fresh,
			"est_usd": round(est_usd, 2),
			"rereads": rereads,
		},
		"by_provider": by_provider,
		"by_activity": sorted(by_activity.items(), key=lambda kv: -kv[1])[:10],
		"procs": procs,
		"open_tasks": open_tasks,
		"open_questions": open_questions,
		"file_locks": file_locks,
	}


def _fmt_k(n):
	if n >= 1_000_000:
		return f"{n / 1_000_000:.2f}M"
	if n >= 1_000:
		return f"{n / 1_000:.0f}k"
	return str(int(n))


def render_html(snap, auto_refresh=True):
	e = html.escape
	ctx = snap["context"]
	tot = snap["totals"]
	pct = min(100, int(ctx["last_tokens"] * 100 / max(ctx["hard"], 1)))
	bar_cls = "danger" if ctx["last_tokens"] >= ctx["hard"] else ("warn" if ctx["last_tokens"] >= ctx["soft"] else "ok")
	m = snap["master"]
	refresh_tag = '<meta http-equiv="refresh" content="5">' if auto_refresh else ""

	prov_rows = "".join(
		f"<tr><td>{e(p)}</td><td>{v['sessions']}</td><td>{_fmt_k(v['fresh'])}</td><td>{_fmt_k(v['total_in'])}</td><td>${v['est_usd']:.2f}</td></tr>"
		for p, v in sorted(snap["by_provider"].items())
	) or "<tr><td colspan='5'>No transcript data yet</td></tr>"

	max_act = max([v for _, v in snap["by_activity"]] + [1])
	act_rows = "".join(
		f"<div class='bar-row'><span class='lbl'>{e(k)}</span>"
		f"<div class='bar-wrap'><div class='bar' style='width:{max(2, int(v * 100 / max_act))}%'></div></div>"
		f"<span class='val'>{_fmt_k(v)}</span></div>"
		for k, v in snap["by_activity"]
	) or "<p class='muted'>No activity stats recorded yet.</p>"

	task_items = "".join(f"<li>{e(t)}</li>" for t in snap["open_tasks"]) or "<li class='muted'>No open tasks</li>"
	q_items = "".join(f"<li>{e(q)}</li>" for q in snap["open_questions"]) or "<li class='muted'>No open questions</li>"
	proc_rows = "".join(
		f"<tr><td>{e(p['kind'])}</td><td>{e(p['name'])}</td><td>{e(p['state'])}</td><td>{e(p['what'][:80])}</td></tr>"
		for p in snap["procs"]
	) or "<tr><td colspan='4' class='muted'>No active processes or agents</td></tr>"
	lock_rows = "".join(
		f"<li><code>{e(fp)}</code> — {e(info.get('owner', ''))} (pid {e(str(info.get('pid', '')))})</li>"
		for fp, info in sorted((snap.get("file_locks") or {}).items())
	) or "<li class='muted'>No active file locks</li>"

	return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">{refresh_tag}
<title>Session Master — {e(snap['project'])}</title>
<style>
  :root {{ --bg:#0f1117; --card:#171a23; --fg:#e6edf3; --muted:#8b949e; --ok:#3fb950; --warn:#d29922; --danger:#f85149; --accent:#58a6ff; --border:#2b313f; }}
  body {{ margin:0; padding:16px; background:var(--bg); color:var(--fg); font:13px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif; }}
  h1 {{ font-size:16px; margin:0 0 12px; display:flex; justify-content:space-between; align-items:center; }}
  h2 {{ font-size:13px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); margin:0 0 8px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:12px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px; }}
  .kpi {{ font-size:22px; font-weight:600; }}
  .muted {{ color:var(--muted); }}
  .meter {{ height:10px; background:#222736; border-radius:5px; overflow:hidden; margin:6px 0; }}
  .meter > div {{ height:100%; }}
  .meter .ok {{ background:var(--ok); }} .meter .warn {{ background:var(--warn); }} .meter .danger {{ background:var(--danger); }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th,td {{ text-align:left; padding:4px 6px; border-bottom:1px solid var(--border); }}
  .bar-row {{ display:flex; align-items:center; gap:8px; margin:4px 0; font-size:12px; }}
  .bar-row .lbl {{ width:125px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  .bar-row .bar-wrap {{ flex:1; height:8px; background:#222736; border-radius:4px; overflow:hidden; }}
  .bar-row .bar {{ height:100%; background:var(--accent); }}
  .bar-row .val {{ width:48px; text-align:right; color:var(--muted); }}
  ul {{ margin:0; padding-left:18px; }}
  .badge {{ padding:2px 6px; border-radius:4px; font-size:11px; background:#222736; }}
</style>
</head>
<body>
<h1><span>Session Master — {e(snap['project'])}</span><span class="badge">kit {e(snap['kit_version'])} · {e(snap['generated_at'])}</span></h1>
<div class="grid">
  <div class="card">
    <h2>Context Window ({e(ctx['provider'] or 'n/a')} · {e(ctx['model'] or 'n/a')})</h2>
    <div class="kpi">{_fmt_k(ctx['last_tokens'])} <span class="muted" style="font-size:12px">/ {_fmt_k(ctx['hard'])} hard</span></div>
    <div class="meter"><div class="{bar_cls}" style="width:{pct}%"></div></div>
    <div class="muted">Soft {_fmt_k(ctx['soft'])} · Hard {_fmt_k(ctx['hard'])} · Master: {e(m['name'])} ({'ALIVE' if m['alive'] else 'idle'})</div>
  </div>
  <div class="card">
    <h2>Efficiency &amp; Spend</h2>
    <div class="kpi">${tot['est_usd']:.2f} <span class="muted" style="font-size:12px">est. USD</span></div>
    <div>Cache hit: <b>{tot['cache_hit_pct']}%</b> ({_fmt_k(tot['cache_read'])} / {_fmt_k(tot['total_in'])})</div>
    <div class="muted">Fresh: {_fmt_k(tot['fresh'])} · Re-reads: {tot['rereads']} · Transcripts: {tot['transcripts']}</div>
  </div>
  <div class="card">
    <h2>By Provider</h2>
    <table><tr><th>Provider</th><th>Rows</th><th>Fresh</th><th>Total In</th><th>Est USD</th></tr>{prov_rows}</table>
  </div>
  <div class="card">
    <h2>Top Activities (Cost Weight)</h2>
    {act_rows}
  </div>
  <div class="card">
    <h2>Open Tasks ({len(snap['open_tasks'])})</h2>
    <ul>{task_items}</ul>
  </div>
  <div class="card">
    <h2>Open Questions ({len(snap['open_questions'])})</h2>
    <ul>{q_items}</ul>
  </div>
  <div class="card">
    <h2>Processes &amp; Agents</h2>
    <table><tr><th>Kind</th><th>Name</th><th>State</th><th>What</th></tr>{proc_rows}</table>
  </div>
  <div class="card">
    <h2>Advisory File Locks</h2>
    <ul>{lock_rows}</ul>
  </div>
</div>
</body>
</html>
"""


def serve(port=8765):
	class Handler(BaseHTTPRequestHandler):
		def log_message(self, fmt, *args):
			pass

		def do_GET(self):
			snap = collect_snapshot()
			if self.path.startswith("/api/snapshot"):
				body = json.dumps(snap, indent=2).encode("utf-8")
				ctype = "application/json; charset=utf-8"
			else:
				body = render_html(snap, auto_refresh=True).encode("utf-8")
				ctype = "text/html; charset=utf-8"
			self.send_response(200)
			self.send_header("Content-Type", ctype)
			self.send_header("Content-Length", str(len(body)))
			self.end_headers()
			self.wfile.write(body)

	srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
	print(f"session-master dashboard listening on http://127.0.0.1:{port}/  (JSON: /api/snapshot; Ctrl-C to stop)")
	try:
		srv.serve_forever()
	except KeyboardInterrupt:
		pass
	finally:
		srv.server_close()


def main(argv=None):
	a = list(sys.argv[1:] if argv is None else argv)
	if "--json" in a:
		print(json.dumps(collect_snapshot(), indent=2))
		return 0
	html_out = None
	if "--html" in a:
		i = a.index("--html")
		if i + 1 >= len(a):
			sys.exit("usage: dashboard.py [--port N] [--once] [--html FILE] [--json]")
		html_out = a[i + 1]
	if "--once" in a or html_out:
		page = render_html(collect_snapshot(), auto_refresh=False)
		if html_out:
			os.makedirs(os.path.dirname(os.path.abspath(html_out)), exist_ok=True)
			with open(html_out, "w", encoding="utf-8") as f:
				f.write(page)
			print(f"dashboard written: {html_out}")
		else:
			print(page)
		return 0
	port = 8765
	if "--port" in a:
		i = a.index("--port")
		port = int(a[i + 1])
	serve(port)
	return 0


if __name__ == "__main__":
	sys.exit(main())
