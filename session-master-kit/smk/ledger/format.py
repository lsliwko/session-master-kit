"""Parsing and formatting of task numbers, token counts and durations; task categories."""
import re
from smk.base.errors import KitError
from smk.base import platform_compat as PC
from smk.base import timefmt
from smk.ledger import host
from smk.project import settings
from smk.ledger import store


# ---- task tokens (10.2.0) ----
# Tokens spent on a task are "tokens" events of kind "t" in the ledger: {"kind": "t", "id": N, "event": "tokens", "tokens": share,
# "date", "agent"?, "model"?, "agent_kind"?, "note"?, "total"? + "split"? (when one count was split over several tasks)}. Written by
# `agent-done` (tasks linked with `brief/agent-add --task` or `agent-done --task`) and `t-tokens`. One count over K tasks is split
# evenly (integer shares, the remainder to the first task), so the task totals add up to the agent totals. Views show
# `- Tokens: 1.2M (3 agents)` after the Status line of a task with tokens; entries without tokens events are unchanged.
def parse_tasks(s):
	"""'3,T5 7' -> [3, 5, 7] (order kept, duplicates dropped); raises KitError with status 2 on a bad item."""
	out = []
	for x in re.split(r"[,\s]+", str(s or "").strip()):
		if not x:
			continue
		v = x[1:] if x[:1] in "Tt" else x
		if not v.isdigit() or int(v) < 1:
			raise KitError(f"usage: --task N[,N] (task numbers, e.g. 3 or T3,T5)\n  missing or wrong: {x}", code=2)
		if int(v) not in out:
			out.append(int(v))
	return out


def parse_count(v, allow_negative=False):
	"""Token count: 1200, 1,200, 1_200, 340k, 1.2M -> int; raises KitError with status 2 otherwise. ALLOW_NEGATIVE (10.8.1, t-tokens corrections): -150k."""
	s = str(v).strip().replace(",", "").replace("_", "")
	m = re.match(r"^(-?)(\d+(?:\.\d+)?)([kKmM]?)$", s)
	if not m or (m.group(1) and not allow_negative):
		raise KitError(f"usage: token count as a number (1200, 340k, 1.2M)\n  missing or wrong: {v}", code=2)
	n = int(round(float(m.group(2)) * {"": 1, "k": 1000, "m": 1000000}[m.group(3).lower()]))
	return -n if m.group(1) else n


def agent_key(name):
	"""10.8.1: agent/job name without a trailing -YYYYMMDD date, lower case: 't81-kit-fix-20261214' and 't81-kit-fix' are the same agent."""
	return re.sub(r"-\d{8}$", "", str(name or "").strip().lower())


def tasks_with_agent_tokens(tasks, agent, events=None, run_id=None):
	"""Return tasks already charged for this run, matching dated and undated names for untagged records."""
	key = agent_key(agent)
	if not key:
		return []
	evs = store.ledger_events(False) if events is None else events
	have = {int(e["id"]) for e in evs if e.get("kind") == "t" and e.get("event") == "tokens" and str(e.get("id")).isdigit()
	        and not e.get("correction") and e.get("tokens") is not None
	        and (e["run_id"] == run_id if run_id and e.get("run_id") else agent_key(e.get("agent")) == key)}
	return [n for n in tasks if n in have]


def fmt_tokens(n):
	"""Format a token count compactly (`1.2M`, `340k`, `999`)."""
	n = int(n)
	if n >= 999500:
		return "%.1fM" % (n / 1e6)
	if n >= 1000:
		return "%dk" % int(n / 1000.0 + 0.5)	# half up (2500 -> 3k)
	return str(n)


def parse_seconds(v):
	"""Duration: 90 (seconds), 45s, 30m, 1.5h, 2h10m, 1d4h -> int seconds; raises KitError with status 2 otherwise."""
	s = str(v).strip().lower()
	if re.match(r"^\d+(\.\d+)?$", s):
		return int(round(float(s)))
	parts = re.findall(r"(\d+(?:\.\d+)?)([dhms])", s)
	if not parts or "".join(a + b for a, b in parts) != s:
		raise KitError(f"usage: duration as seconds or 45s / 30m / 1.5h / 2h10m / 1d4h\n  missing or wrong: {v}", code=2)
	return int(round(sum(float(a) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[b] for a, b in parts)))


def fmt_dur(sec):
	"""45.00 s, 12m, 2h10m, 1d4h."""
	sec = max(float(sec), 0)
	if sec < 60:
		return PC.format_seconds(sec)
	m = int(sec) // 60
	if m < 60:
		return f"{m}m"
	h, m = divmod(m, 60)
	if h < 24:
		return f"{h}h{m}m" if m else f"{h}h"
	d, h = divmod(h, 24)
	return f"{d}d{h}h" if h else f"{d}d"


_epoch = timefmt.parse_local


# ---- ledger fields (10.2.0) ----
# Optional fields of tasks and questions, each an event of the item (or a field of its add/asked/answer/done/reopen event). Views show
# a `- Ledger:` line (tasks, questions) and a `- Created:` line (questions with explicit provenance flags) after the Status line only
# when the item has such data; auto-filled fields (batch, kit, asked_at, answered_at, answer_type, session name) are kept in the ledger
# for history and `report` and never change a view.
T_CATEGORIES = tuple(settings.checked("task_categories", host.up("CONFIG").get("task_categories")) or ("art", "board", "code", "ui", "story", "voice", "video", "kit", "test", "docs", "ops"))


if "master" not in T_CATEGORIES:
	T_CATEGORIES += ("master",)


KIND_ALIASES = {"paint": "art", "icon": "art", "portrait": "art", "sprite": "art", "terrain": "art", "picture": "art", "map": "board",
                "voiceover": "voice", "audio": "voice", "interlude": "video", "trailer": "video", "review": "test", "check": "test",
                "doc": "docs", "document": "docs", "text": "story", "dialog": "ui", "gui": "ui", "build": "ops", "release": "ops", "deploy": "ops"}


def check_choice(value, allowed, flag):
	"""Return VALUE when it is None or in ALLOWED, else print a usage line for FLAG and exit 2."""
	if value is not None and value not in allowed:
		raise KitError(f"usage: {flag} one of {'|'.join(allowed)}\n  missing or wrong: {value}", code=2)
	return value


def kind_category(kind):
	"""Task category of a free agent kind (board-fix -> board): config `kind_categories` (exact kind), then the first category or alias
	(KIND_ALIASES, config `kind_aliases`) that starts a word of the kind (up to 3 letters: is the whole word), else None."""
	if not kind or kind == "?":
		return None
	k = str(kind).lower()
	config = host.up("CONFIG")
	exact = config.get("kind_categories") or {}
	if k in exact:
		return exact[k]
	extra = config.get("kind_aliases") or {}
	try:
		key = (k, tuple(extra.items()))
		hit = _KIND_MEMO.get(key, _KIND_MEMO)
	except TypeError:	# unhashable config values: no memo
		return _kind_match(k, extra)
	if hit is _KIND_MEMO:
		if len(_KIND_MEMO) >= 4096:
			_KIND_MEMO.clear()
		hit = _KIND_MEMO[key] = _kind_match(k, extra)
	return hit


# The dashboard asks for the same few kinds 100k+ times per page; each miss runs ~30 regex searches.
_KIND_MEMO = {}


def _kind_match(k, extra):
	"""Return the category whose name or alias (built in, or from EXTRA) starts a word of the kind text K, or None."""
	# "ui" is not in "build", "test" not in "latest"; a name of up to 3 letters must be the whole word ("gui" is not in "guide")
	starts = lambda w: re.search(r"(?<![^\W_])" + re.escape(str(w).lower()) + (r"s?(?![^\W_])" if len(str(w)) <= 3 else ""), k)
	for c in T_CATEGORIES:
		if starts(c):
			return c
	for a, c in sorted(dict(KIND_ALIASES, **extra).items(), key=lambda kv: -len(kv[0])):
		if starts(a):
			return c
	return None


def _num(v, default=0.0):
	"""Return float(V), or DEFAULT when V is not a number."""
	try:
		return float(v)
	except (TypeError, ValueError):
		return default
