"""Activity log: records every lifecycle event in a JSONL file and shows the newest ones (`master.py activity [N]`).

Install: copy this file to session-master-kit/plugins/activity_log.py. Optional config in session-master-kit/session-master-config.json:
  "plugins": {"activity_log": {"max_lines": 2000, "events": ["agent_add", "agent_done", "q_add", "t_done"]}}
("events" omitted = all events). The log lives in the kit state dir: <state dir>/plugins/activity_log/events.jsonl.
`claim` prints how many events were recorded since the previous claim.
"""
import json
import os
import sys

version = "1.0.0"
requires = ">=9.10"

EVENTS = ("agent_add", "agent_done", "proc_add", "proc_end", "q_add", "q_answer", "t_add", "t_done", "handover_check")


def _pc():
	"""The shared platform_compat module (loaded by master.py; loaded from the kit folder when run on its own)."""
	mod = sys.modules.get("smk_platform_compat")
	if mod is None:
		import importlib.util
		up = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))	# the kit folder, or examples/ in a kit checkout
		path = next(p for p in (os.path.join(up, "platform_compat.py"),
		                        os.path.join(os.path.dirname(up), "session-master-kit", "platform_compat.py")) if os.path.isfile(p))
		spec = importlib.util.spec_from_file_location("smk_platform_compat", path)
		mod = importlib.util.module_from_spec(spec)
		sys.modules["smk_platform_compat"] = mod
		spec.loader.exec_module(mod)
	return mod


def register(api):
	"""Register the activity log: records master events and shows the latest ones."""
	cfg = api.config()
	max_lines = int(cfg.get("max_lines", 2000))
	wanted = [e for e in (cfg.get("events") or EVENTS) if e in EVENTS]
	path = api.state_path("events.jsonl")
	mark = api.state_path("claim-mark")

	def read():
		"""Return the recorded activity rows."""
		try:
			with open(path, encoding="utf-8") as f:
				return [json.loads(l) for l in f if l.strip()]
		except (OSError, ValueError):
			return []

	def record(payload):
		"""Append one activity row for PAYLOAD."""
		with open(path, "a", encoding="utf-8") as f:
			f.write(json.dumps(dict(payload), ensure_ascii=False, default=str) + "\n")
		rows = read()
		if len(rows) > max_lines:	# keep the newest max_lines
			tmp = path + ".tmp"
			with open(tmp, "w", encoding="utf-8") as f:
				for r in rows[-max_lines:]:
					f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
			_pc().replace_atomic(tmp, path)

	def short(r):
		"""Format the row R as a short one-line summary."""
		keys = [k for k in ("id", "agent", "pid", "title", "state", "what", "text") if r.get(k) not in (None, "")]
		return "%s %s %s" % (r.get("time", "?"), r.get("event", "?"), " ".join("%s=%s" % (k, str(r[k])[:60]) for k in keys[:3]))

	def command(args):
		"""Print the last N activity rows."""
		n = int(args[0]) if args and args[0].isdigit() else 20
		rows = read()
		for r in rows[-n:]:
			print(short(r))
		if not rows:
			print("activity log empty (%s)" % path)
		return 0

	def on_claim():
		"""Show the latest activity when a session claims the master role."""
		rows = read()
		try:
			with open(mark) as f:
				seen = int(f.read().strip() or 0)
		except (OSError, ValueError):
			seen = 0
		with open(mark, "w") as f:
			f.write(str(len(rows)))
		new = max(0, len(rows) - seen) if len(rows) >= seen else len(rows)
		return "activity log: %d event(s) since the previous claim (`master.py activity`)" % new if new else None

	def on_status():
		"""Show the latest activity in the status output."""
		rows = read()
		return "last activity: " + short(rows[-1]) if rows else None

	for ev in wanted:
		api.on(ev, record)
	api.command("activity", command, help="newest lifecycle events (default 20)", args="[N]")
	api.on_claim(on_claim)
	api.on_status(on_status)
