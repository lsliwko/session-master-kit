#!/usr/bin/env python3
"""Antigravity CLI (agy): every Gemini-specific constant and function of the kit (interface and defaults: Provider in smk/providers/base.py).

Python 3.8+ standard library only. Shared helpers are reached as `self.P.<name>` (the live view of providers/__init__.py),
so test patches on providers/__init__.py still apply.
"""
import datetime
import glob
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import contextlib
import pathlib
import urllib.parse

from .base import Provider
from smk.base import once
from smk.base import reuse
from smk.base import side_files
from .compact_advice import compact_advice as _compact_advice


def _prices(today):
	"""-> the price rows (USD per 1M tokens: input, cache read, cache write, output) valid on TODAY (YYYY-MM-DD).

	From https://ai.google.dev/gemini-api/docs/pricing, read 2026-12-25 (standard tier, text, prompts up to 200k)."""
	rows = {
		"gemini-4-carbon": (4.0, 0.2, 4.0, 20.0),
		"gemini-4-neon": (3.0, 0.15, 3.0, 15.0),
		"gemini-4-hydrogen": (1.5, 0.075, 1.5, 7.5),
		"gemini-helium": (1.5, 0.075, 1.5, 7.5),
		"gemini-3.8-flash": (0.75, 0.075, 0.75, 3.75),
		"gemini-3.6-flash": (0.75, 0.075, 0.75, 3.75),
		"gemini-3.5-flash-lite": (0.3, 0.03, 0.3, 2.5),
		"gemini-3.1-flash-lite": (0.25, 0.025, 0.25, 1.5),
		"gemini-3.1-pro": (2.0, 0.2, 2.0, 12.0),
		"gemini-3-flash": (0.5, 0.05, 0.5, 3.0),
		"gemini-2.5-flash-lite": (0.1, 0.01, 0.1, 0.4),
		# not on the page any more, or a model id the page does not name
		"gemini-4": (3.0, 0.15, 3.0, 15.0),
		"gemini-2.5-pro": (1.25, 0.31, 1.25, 10.0),
		"gemini-2.5-flash": (0.15, 0.0375, 0.15, 0.6),
		"flash-lite": (0.3, 0.03, 0.3, 2.5),
		"flash": (0.75, 0.075, 0.75, 3.75),
		"pro": (2.5, 0.25, 2.5, 15.0),
	}
	if today >= "2027-01-01":
		rows.update(dict.fromkeys(("gemini-3.8-flash", "gemini-3.6-flash", "flash"), (1.5, 0.15, 1.5, 7.5)))
	if today >= "2027-01-12":	# Gemini 4 models: cache writes cost 1.25x the input price
		for key, (inp, read, _write, out) in list(rows.items()):
			if key.startswith(("gemini-4", "gemini-helium")):
				rows[key] = (inp, read, 1.25 * inp, out)
	return rows


_LOG_REQUEST = re.compile(r"<USER_REQUEST>(.*?)(?:</USER_REQUEST>|\Z)", re.S)
_LOG_JOB = re.compile(r"/agents/([\w.\-]+)/(?:[\w.\-]+/)*[\w\-]*(?:prompt|brief)[\w\-]*\.md")


def _log_command(call):
	"""The command line of a Gemini run_command call ('' for other tools)."""
	if not isinstance(call, dict) or call.get("name") != "run_command":
		return ""
	v = str((call.get("args") or {}).get("CommandLine") or "")
	if v.startswith('"'):
		try:
			v = str(json.loads(v))
		except ValueError:
			pass
	return v


class GeminiProvider(Provider):
	"""The Antigravity (agy) provider of the Gemini models."""

	CONTEXT_END_MARKS = ("input token count exceeds", "exceeds the maximum number of tokens")
	NAME = "gemini"
	LABEL = "Gemini / Antigravity"
	HOOKS_FILE = ".agents/hooks.json"
	AGENT_MAIL = "mailbox"	# Antigravity takes hooks from the project's file only, none for one run
	BINS = ("agy", "antigravity")
	DIRS = ("~/.gemini",)
	ENVS = ("ANTIGRAVITY_CONVERSATION_ID", "GEMINI_API_KEY")
	SIGN_IN_ENVS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
	SESSION_ENVS = ("ANTIGRAVITY_CONVERSATION_ID", "GEMINI_SESSION_PID")
	SESSION_ID_ENVS = ("ANTIGRAVITY_CONVERSATION_ID",)
	PID_ENVS = ("GEMINI_SESSION_PID",)
	PROJECT_DIR_ENVS = ("GEMINI_PROJECT_DIR",)
	MASTER_DIR_ENVS = ("GEMINI_MASTER_DIR",)
	EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
	EFFORT_FLAG = "--effort"
	EFFORT_CLI = "agy"
	TIERS = {"top": "gemini-4-neon-high", "mid": "gemini-helium-high", "light": "gemini-helium-low", "deep": "gemini-4-carbon-high"}
	PRICING = _prices(time.strftime("%Y-%m-%d"))	# the model keys; the price of a date: prices_on()
	KNOWN_MODELS = ["gemini-4-neon-high", "gemini-helium-high", "gemini-helium-low", "gemini-4-carbon-high",
	                "gemini-4-neon-xhigh", "gemini-3.5-flash-lite"]
	EXEMPT_AGENT_TYPES = ("research", "browser", "image-generator")
	MODEL_KEYWORDS = ("gemini", "flash", "neon", "pro-high", "helium", "hydrogen", "carbon")
	SKILL_PATH = ".agents/skills/handover-session-master/SKILL.md"
	PROJECT_DIRS = (".agents", ".gemini")	# the project folder of agy, and .gemini of older projects
	INSTRUCTION_FILES = ("GEMINI.md",)
	SKILL_LABEL = "Antigravity"
	COMPACT_COMMAND = "/compact"
	SELF_COMPACT_REASON = ("not possible: the kit starts none; `agy -p \"/compact\" --conversation ID` compacts a finished print "
	                       "conversation by hand")
	CACHE_TTL_NOTE = "no setting: implicit caching has no lifetime choice"
	CACHE_LIFETIME_MINUTES = 5	# the default minimum lifetime of the pricing page
	MODEL_WINDOWS = {"gemini": 1000000}
	HELPER_CLI = {"bins": ("agy",), "model": "", "model_flag": ["--model"], "argv": ["-p", "{prompt}"]}
	# The one place that reads the name of the retired program: a saved setting or a command that says it means antigravity.
	OLD_NAMES = {"gemini-cli": "antigravity"}
	ALIASES = ("agy", "antigravity", *OLD_NAMES)
	HOOK_TEMPLATE_HOSTS = {"antigravity": "gemini"}	# installer --provider names -> this provider
	HELPER_PRIORITY = 3
	CHART_LABEL = "Gemini"
	DEFAULT_RULE = {
		"complexity": "very_high",
		"instructions": "Very suitable for research, huge context reads, GCP stacks.",
		"agent_context": 200000,
	}
	QUOTA_SOURCE = "antigravity-log"
	QUOTA_CACHE = ("agy-usage-cache.json", "agy", 120)	# written by _probe_gemini_agy_usage
	PROTOCOLS = ("antigravity",)
	PROTOCOL_FEATURES = {"antigravity": ("queued_nudges",)}	# Antigravity cannot inject text after a tool call: nudges wait for the next turn
	TRANSCRIPT_FORMATS = ("antigravity",)
	EVENT_FORMATS = ("antigravity",)
	SNIFF_PRIORITY = 10	# asked first when a transcript format is guessed
	HOOK_DETECT_PRIORITY = 10	# asked first when a hook payload is recognised
	TRANSCRIPT_DIR_ENVS = ("ANTIGRAVITY_BRAIN_DIR", "GEMINI_TRANSCRIPTS_DIR")

	TOOL_ALIASES = {
		"run_command": "Bash",
		"run_shell_command": "Bash",	# this and `replace`: names of an older program
		"edit_file": "Edit",
		"replace": "Edit",
		"write_file": "Write",
		"read_file": "Read",
		"invoke_subagent": "Agent",
		"send_message": "SendMessage",
		"search_web": "WebSearch",
		"manage_task": "TaskOutput",
		"manage_subagents": "TaskOutput",
	}

	def detect_cmd(self, n, tail, stem):
		"""True when the executable name N (with the script arguments TAIL, script file stem STEM) is the agy CLI."""
		if n in ("agy", "antigravity"):
			return True
		if n in ("node", "bun") and any(re.search(r"/antigravity(/|$)", t) for t in tail):
			return True
		return n in ("python", "python3") and stem in ("antigravity", "agy")

	def host_detected(self, host):
		"""True when the Antigravity host is installed (installer --provider detection)."""
		return self._find_agy_bin() or shutil.which("antigravity")

	@property
	def SUBAGENT_CLI(self):
		"""The one-shot sub-agent command: agy (by path when PATH does not give it), else ""."""
		agy = self._find_agy_bin()
		if agy:
			return ("agy" if agy == shutil.which("agy") else self.P.PC.quote_arg(agy)) + " -p"
		return ""

	AGENT_STARTUP = "response"
	AGENT_SESSION_KEY = "CONVERSATION"
	AGENT_OUTPUTS = ("agy.json", "agy.err")
	AGENT_REQUIRES_STATUS = True
	AGENT_DEFAULT_MINUTES = 180
	QUOTA_ALWAYS_REFRESH = True	# the five-hour window moves quickly

	def agent_ground_rules(self):
		return ("- Run long commands in the foreground with a time limit; never leave detached loops or background processes running\n"
		        "  when you stop.\n")

	def agent_quota_refusal(self, quota):
		for window in quota.get("windows") or [quota]:
			if any(window.get(k) in ("gemini-5h", "5h") for k in ("slot", "window")):
				pct = window.get("remaining_pct")
				if pct is not None and pct < 5:
					reset = window.get("resets_at") or "unknown"
					return f"Gemini 5h quota {pct:g}% remaining, launch refused below 5%. Reset time {reset}"
		return ""

	def agent_executable(self, program):
		"""Use the configured Antigravity executable."""
		return self._find_agy_bin()

	def agent_command(self, config, root, work, index, report, model=None, effort=None):
		"""Use Antigravity's normal permission mode and a JSON response."""
		args = ["agy", "--output-format", "json", "--add-dir", work, "--add-dir", index]
		if model:
			args += ["--model", model]
		return args + self.effort_args(model, effort)

	def agent_resume(self, args, session, effort):
		"""Address only the saved conversation."""
		return args + ["--conversation", session] + self.effort_args(None, effort)

	def agent_extra(self, args, extra):
		"""Refuse changes to default permissions, output protocol and conversation routing."""
		for arg in extra:
			flag = arg.split("=", 1)[0].lstrip("-")
			if ("dangerously-skip-permissions" in arg or flag in
			        ("", "mode", "settings", "permission-mode", "approval-mode", "yolo", "y", "model", "m",
			         "effort", "output-format", "o", "print-timeout", "p", "prompt", "conversation", "resume")):
				raise ValueError(f"unsupported agy launch option {arg!r} (default permissions only)")
		return args + extra

	@staticmethod
	def agent_prompt(work):
		"""Keep the original brief and each continuation in submission order."""
		path = work / "prompt.md"
		n = 0
		while path.exists():
			n += 1
			path = work / f"prompt-{n}.md"
		return path

	@staticmethod
	def _agent_json(raw):
		"""Accept one response object, optionally preceded by progress lines."""
		text = raw.decode("utf-8-sig").strip()
		if not text.startswith("{"):
			start = re.search(r"(?m)^[ \t]*\{", text)
			if not start or text.startswith("["):
				raise ValueError("missing response")
			text = text[start.start():]
		doc = json.loads(text)
		if not isinstance(doc, dict) or not isinstance(doc.get("response"), str):
			raise ValueError("missing response")
		doc["response"].encode("utf-8")
		if doc.get("model") is not None and not isinstance(doc["model"], str):
			raise ValueError("invalid model")
		cid = doc.get("conversation_id")
		if cid is not None and (not isinstance(cid, str) or (cid and not re.fullmatch(r"\w[\w-]*", cid))):
			raise ValueError("invalid conversation ID")
		return doc

	def recover_session(self, work):
		"""Read a saved response when a launcher exited before recording its conversation."""
		path = work / "agy.json"
		if not path.is_file():
			return {}
		doc = self._agent_json(path.read_bytes())
		return dict(agent_id=doc.get("conversation_id"), observed_model=doc.get("model"))

	@staticmethod
	def agent_quota(stats, quota, when):
		"""Store the remaining balances separately for each billing window."""
		for window in quota.get("windows") or [quota]:
			labels = {"gemini-5h": "five_hour", "5h": "five_hour", "gemini-weekly": "weekly", "weekly": "weekly"}
			key = labels.get(window.get("slot")) or labels.get(window.get("window"))
			pct = window.get("remaining_pct")
			if key and pct is not None:
				stats[key + "_" + when] = pct
				if when == "after" and key == "five_hour":
					reset = window.get("resets_at")
					print(f"Gemini 5h quota left: {pct:.2f}%" + (f" (refills {reset})" if reset else ""))

	def run_agent(self, args, root, env, prompt, report, log, status, kind, session, record, deadline, check_quota, stop):
		"""Run bounded continuations under one deadline and return one combined usage record."""
		pc = self.P.PC
		stats = dict(tokens=None, commands=0, index_searches=0, greps=0, continued=0, status="UNFINISHED")
		observed = {}
		message = ("Read the instructions in %s and carry them out. The job status file is %s. "
		           "End it with a new line STATUS: DONE, BLOCKED or HANDOFF, also when the task is only a question; "
		           "an earlier STATUS line does not count.") % (prompt, status)
		if not pc.path_under(pc.path_key(status), pc.path_key(str(root))) and os.path.isdir(os.path.dirname(status)):
			args += ["--add-dir", os.path.dirname(status)]
		with log.open("ab") as output:
			for attempt in range(4):
				stop()
				if attempt:
					try:
						check_quota(self.NAME)
					except ValueError as exc:
						if type(exc).__name__ == "QuotaRefused":
							stats["status"] = "QUOTA"
						print(exc, file=sys.stderr)
						return 3, observed, stats
					self.P.write_atomic(str(self.agent_prompt(prompt.parent)), message.encode("utf-8"))
				left = deadline - time.monotonic()
				if left <= 0:
					pc.kill_agent_children(env.get("SMK_AGENT_RUN_TOKEN"))
					stats["status"] = "TIMEOUT"
					return 124, observed, stats
				cmd = args + ["-p", message, "--print-timeout", "%ds" % max(1, int(left))]
				before = self._status_lines(status)
				stats["continued"] = attempt

				try:
					with pc.owned_process(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
					                      stderr=subprocess.PIPE) as proc:
						record(worker_pid=proc.pid)
						raw, errors = pc.wait_worker(proc, deadline, stop, capture=True)
				except subprocess.TimeoutExpired as exc:
					raw, errors = exc.output or b"", exc.stderr or b""
					stats["status"] = "TIMEOUT"
					print("agy: time limit reached, worker exited", file=sys.stderr)
				stamp = os.urandom(6).hex()
				for suffix, data in ((".err", errors), (".json", raw)):
					path = log.with_suffix(suffix)
					if path.is_file():
						path.replace(path.with_name("agy-" + stamp + suffix))
					self.P.write_atomic(str(path), data)
				output.write(errors + raw + b"\n")
				output.flush()
				if stats["status"] == "TIMEOUT":
					return 124, observed, stats
				try:
					doc = self._agent_json(raw)
				except ValueError:
					stats["status"] = "BROKEN_JSON"
					print("agy: invalid JSON response", file=sys.stderr)
					return proc.returncode or 1, observed, stats
				answer = doc["response"]
				cid = doc.get("conversation_id") or session
				if cid:
					if session and cid != session:
						stats["status"] = "SESSION_MISMATCH"
						print("agy: invalid or changed conversation ID", file=sys.stderr)
						return 1, observed, stats
					if not session:
						args += ["--conversation", cid]
					session = observed["agent_id"] = cid
				self.P.write_atomic(str(report), answer.encode())
				if isinstance(doc.get("model"), str) and doc["model"]:
					observed["observed_model"] = doc["model"]
				record(**observed)
				usage = doc.get("usage")
				if isinstance(usage, dict):
					for key, field in (("tokens", "total_tokens"), ("commands", "commands"), ("tokens_in", "input_tokens"),
					                   ("tokens_out", "output_tokens"), ("tokens_cached", "cache_read_tokens"),
					                   ("tokens_thinking", "thinking_tokens")):
						if type(usage.get(field)) is int and usage[field] >= 0:
							stats[key] = (stats.get(key) or 0) + usage[field]
				error = str(doc.get("error") or "")
				if str(doc.get("status")).upper() != "SUCCESS" and re.search(r"(?i)quota (reached|exceeded)|RESOURCE_EXHAUSTED|rate limit", error):
					stats["status"] = "QUOTA"
					reset = self._RESET_IN_RE.search(error)
					duration = reset[0][len("Resets in"):].strip() if reset and any(reset.groups()) else ""
					print("agy: quota stop, not a crash" + (f" (resets in {duration})" if duration else "") + ", work retained: " + error, file=sys.stderr)
					return 3, observed, stats
				if proc.returncode not in (0, 3):
					stats["status"] = "FAILED"
					return proc.returncode, observed, stats
				if not proc.returncode and str(doc.get("status")).upper() != "SUCCESS":
					stats["status"] = "FAILED"
					return 1, observed, stats
				after = self._status_lines(status)
				line = after[-1] if after and after != before else ""
				if re.match(r"STATUS: (BLOCKED|HANDOFF|FAILED|PARTIAL|STOPPED|CANCELLED|PAUSED|WAITING)\b", line or ""):
					stats["status"] = line.split()[1]
					return 3, observed, stats
				if not proc.returncode and answer.strip() and (re.match(r"STATUS: DONE\b", line or "") or (kind == "sweep" and after is None)):
					stats["status"] = "SUCCESS"
					return 0, observed, stats
				if not session or attempt == 3:
					break
				message = ("Continue the unfinished job from %s. Read %s if present. Preserve completed work. "
				           "End the status file with STATUS: DONE, BLOCKED or HANDOFF and return a report.") % (prompt, status)
				print(f"agy: continuing unfinished job ({attempt + 1}/3)")
		print(f"agy: unfinished job after {stats['continued']} continuations, work retained", file=sys.stderr)
		return 3, observed, stats

	@staticmethod
	def _status_lines(path):
		"""Require a fresh status declaration, even when progress touches a previous report."""
		try:
			with open(path, encoding="utf-8", errors="replace") as stream:
				return [line.strip() for line in stream if line.lstrip().startswith("STATUS:")]
		except FileNotFoundError:
			return None
		except OSError:
			return []

	# ---- quota ----

	def quota_native(self, quota, state_dir, config, now, force_refresh=False):
		"""Return (answer, recovered note): `agy usage`, else the Antigravity CLI log, else the recent rate-limit error scan."""
		probe = self._probe_gemini_agy_usage(quota, state_dir=state_dir, config=config, now=now, force_refresh=force_refresh)
		note = ""
		if probe is None:
			native = self._probe_gemini_native(quota, now=now)
			if isinstance(native, dict):
				if native.get("remaining_pct") is not None:
					probe = native
				elif native.get("recovered_note"):
					note = native["recovered_note"]
		if probe is None:
			probe = quota._probe_recent_rate_limit_errors(self.NAME, now=now)
		return probe, note

	def rate_limit_paths(self, now):
		"""Return the Antigravity transcripts (~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl; $GEMINI_HOME)."""
		home = os.path.expanduser(os.environ.get("GEMINI_HOME") or "~/.gemini")
		return glob.glob(os.path.join(home, "antigravity", "brain", "*", ".system_generated", "logs", "transcript.jsonl"))

	def quota_resets_ok(self, data, now):
		"""`agy usage` may list resets that happened before the fetch (already reflected); a reset after it, or a bad epoch, makes it stale."""
		epochs = data.get("reset_epochs", [])
		return isinstance(epochs, list) and not any(
			type(epoch) not in (int, float) or not 0 < epoch < float("inf") or data["fetched_at"] < epoch <= now for epoch in epochs)

	_GLOG_LINE_RE = re.compile(r"^([IWEF])(\d{2})(\d{2})\s+(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?\s+")
	_RESET_IN_RE = re.compile(r"Resets in\s+(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?", re.I)

	def _parse_glog_epoch(self, month_s, day_s, hh_s, mm_s, ss_s, now_ts):
		"""Epoch seconds of a glog timestamp (no year): the current year, or the previous one near a year boundary."""
		try:
			now_dt = datetime.datetime.fromtimestamp(now_ts)
			year = now_dt.year
			dt = datetime.datetime(year, int(month_s), int(day_s), int(hh_s), int(mm_s), int(ss_s))
			# Handle year boundary (e.g. Dec 31 log read on Jan 1)
			if dt.timestamp() > now_ts + 86400.0 * 7:
				dt = dt.replace(year=year - 1)
			return dt.timestamp()
		except Exception:
			return None

	def _find_agy_bin(self):
		"""Locate the Antigravity CLI binary (`agy`), respecting AGY_BIN and GEMINI_HOME isolation."""
		if "AGY_BIN" in os.environ:
			val = str(os.environ.get("AGY_BIN") or "").strip()
			if val.lower() in ("", "0", "none", "false", "off"):
				return None
			p = os.path.expanduser(val)
			return p if (os.path.isfile(p) and os.access(p, os.X_OK)) else None
		if "GEMINI_HOME" in os.environ:
			return self.P.PC.find_program("agy", (os.path.join(os.environ["GEMINI_HOME"], "bin"),))
		return self.P.PC.find_program("agy", ("$PATH", "~/.gemini/bin"))

	def _parse_agy_usage_json(self, quota, raw_text, now_ts):
		"""Parse `agy usage --json` output into a normalized Gemini quota probe dict."""
		txt = str(raw_text or "").strip()
		if not txt:
			return None
		idx = txt.find("{")
		if idx < 0:
			return None
		try:
			doc = json.loads(txt[idx:])
		except Exception:
			return None
		if not isinstance(doc, dict):
			return None
		cmd = doc.get("command")
		data = cmd.get("data") if isinstance(cmd, dict) else None
		groups = data.get("groups") if isinstance(data, dict) else None
		if not isinstance(groups, list) or not groups:
			return None

		gem_group = None
		for grp in groups:
			if not isinstance(grp, dict):
				continue
			gname = str(grp.get("name") or "").lower()
			buckets = grp.get("buckets") if isinstance(grp.get("buckets"), list) else []
			if "gemini" in gname or any(str((b or {}).get("id") or "").lower().startswith("gemini") for b in buckets if isinstance(b, dict)):
				gem_group = grp
				break
		if gem_group is None and len(groups) == 1 and isinstance(groups[0], dict):
			gem_group = groups[0]
		if not isinstance(gem_group, dict):
			return None

		buckets = gem_group.get("buckets") if isinstance(gem_group.get("buckets"), list) else []
		windows = []
		for b in buckets:
			if not isinstance(b, dict):
				continue
			frac = b.get("remaining_fraction")
			if frac is None and b.get("remaining_pct") is not None:
				try:
					frac = float(b["remaining_pct"]) / 100.0
				except (TypeError, ValueError, OverflowError):
					frac = None
			if frac is None:
				continue
			try:
				frac = float(frac)
			except (TypeError, ValueError, OverflowError):
				continue
			if not math.isfinite(frac):	# "NaN" is no reading: min and max would turn it into a full allowance
				continue
			rem_pct = round(max(0.0, min(100.0, frac * 100.0)), 2)
			used_pct = round(max(0.0, min(100.0, 100.0 - rem_pct)), 1)
			win_lbl = str(b.get("window") or b.get("id") or "window").strip()
			reset_ep = quota._parse_iso_epoch(b.get("reset_time") or b.get("resets_at"))
			windows.append({
				"slot": str(b.get("id") or win_lbl),
				"window": win_lbl,
				"used_pct": used_pct,
				"remaining_pct": rem_pct,
				"resets_at": quota._fmt_epoch_iso(reset_ep) if reset_ep else "",
				"resets_epoch": reset_ep,
			})
		if not windows:
			return None

		best = min(windows, key=lambda w: (w["remaining_pct"], 0 if w["window"] == "weekly" else 1))
		group_name = str(gem_group.get("name") or "Gemini Models").strip()
		win_parts = [f"{w['window']}: {w['used_pct']:.0f}% used ({w['remaining_pct']:.0f}% left)" for w in windows]
		detail = f"Antigravity ({group_name}) · " + " · ".join(win_parts)
		clean_windows = [{k: v for k, v in w.items() if k != "resets_epoch"} for w in windows]
		reset_epochs = [w["resets_epoch"] for w in windows if w.get("resets_epoch")]
		return {
			"remaining_pct": best["remaining_pct"],
			"window": best["window"],
			"resets_at": best["resets_at"],
			"source": "agy-usage",
			"plan": "",
			"windows": clean_windows,
			"detail": detail,
			"_reset_epochs": reset_epochs,
		}

	def _probe_gemini_agy_usage(self, quota, state_dir=None, config=None, now=None, force_refresh=False):
		"""Query Antigravity CLI (`agy usage --json`) for authoritative Gemini weekly/5h quota, with on-disk caching."""
		agy_bin = self._find_agy_bin()
		if not agy_bin:
			return None
		now_ts = time.time() if now is None else float(now)
		pq_cfg = (config or {}).get("provider_quotas") if isinstance(config, dict) else None
		ttl = 120.0
		if isinstance(pq_cfg, dict) and pq_cfg.get("agy_cache_ttl_seconds") is not None:
			try:
				ttl = max(0.0, float(pq_cfg["agy_cache_ttl_seconds"]))
			except (TypeError, ValueError):
				ttl = 120.0
		err_ttl = min(30.0, ttl) if ttl > 0 else 0.0
		cache_path = os.path.join(state_dir, "agy-usage-cache.json") if state_dir else None

		if cache_path and not force_refresh and (ttl > 0 or quota.cache_only()):
			try:
				with open(cache_path, encoding="utf-8") as f:
					cached = json.load(f)
				if isinstance(cached, dict) and cached.get("agy_bin") == agy_bin:
					fetched_at = float(cached.get("fetched_at") or 0.0)
					age = now_ts - fetched_at
					if cached.get("error"):
						if 0.0 <= age < err_ttl:
							return None
					elif isinstance(cached.get("probe"), dict) and 0.0 <= age < quota._cache_limit(ttl):
						reset_eps = cached.get("reset_epochs") or []
						expired_reset = any(fetched_at < float(ep) <= now_ts for ep in reset_eps if ep)
						if not expired_reset:
							return dict(cached["probe"])
			except Exception:
				pass
		if quota.cache_only():	# 10.8.1: hooks never run `agy usage` (~3 s, 10 s timeout); dashboard/CLI refresh the cache
			return None

		parsed = None
		try:
			proc = subprocess.run([agy_bin, "usage", "--json"], capture_output=True, timeout=10, **self.P.PC.text_kwargs())
			if quota._auth_error(getattr(proc, "stderr", ""), proc.stdout):
				parsed = self.login_required("agy-usage")
			elif proc.returncode == 0 and (proc.stdout or "").strip():
				parsed = self._parse_agy_usage_json(quota, proc.stdout, now_ts)
		except Exception:
			parsed = None

		if cache_path:
			try:
				os.makedirs(state_dir, exist_ok=True)
				if parsed is not None:
					reset_eps = parsed.pop("_reset_epochs", [])
					entry = {"fetched_at": now_ts, "agy_bin": agy_bin, "probe": parsed, "reset_epochs": reset_eps}
				else:
					entry = {"fetched_at": now_ts, "agy_bin": agy_bin, "error": True}
				self.P.write_atomic(cache_path, json.dumps(entry))	# 10.8.1: unique tmp + fsync + replace_retry
			except Exception:
				if parsed is not None:
					parsed.pop("_reset_epochs", None)
		elif parsed is not None:
			parsed.pop("_reset_epochs", None)
		return parsed

	def _probe_gemini_native(self, quota, now=None):
		"""Inspect Antigravity/Gemini local CLI logs for HTTP 429 RESOURCE_EXHAUSTED cooldown & recovery (zero network)."""
		now_ts = time.time() if now is None else float(now)
		gem_home = os.path.expanduser(os.environ.get("GEMINI_HOME") or "~/.gemini")
		log_files = glob.glob(os.path.join(gem_home, "antigravity", "log", "cli-*.log"))
		cli_link = os.path.join(gem_home, "antigravity", "cli.log")
		if not log_files and os.path.isfile(cli_link):
			log_files = [cli_link]
		if not log_files:
			return None
		log_files.sort(key=self.P.PC.safe_mtime, reverse=True)

		latest_err_ts = None
		latest_reset_epoch = None
		latest_ok_ts = None
		for fp in log_files[:2]:
			try:
				size = os.path.getsize(fp)
				with open(fp, "rb") as f:
					if size > 524288:
						f.seek(size - 524288)
						f.readline()
					lines = f.read().decode("utf-8", errors="ignore").splitlines()
			except Exception:
				continue
			for line in lines:
				m = self._GLOG_LINE_RE.match(line)
				if not m:
					continue
				lvl, mo, dy, hh, mm, ss = m.groups()
				ts = self._parse_glog_epoch(mo, dy, hh, mm, ss, now_ts)
				if ts is None:
					continue
				if ("RESOURCE_EXHAUSTED" in line or "HTTP 429" in line or "Individual quota reached" in line):
					if latest_err_ts is None or ts >= latest_err_ts:
						latest_err_ts = ts
						rm = self._RESET_IN_RE.search(line)
						if rm and any(rm.groups()):
							hrs = int(rm.group(1) or 0)
							mins = int(rm.group(2) or 0)
							secs = int(rm.group(3) or 0)
							latest_reset_epoch = ts + hrs * 3600 + mins * 60 + secs
						else:
							latest_reset_epoch = None
				elif lvl == "I" and ("streamGenerateContent" in line or "generateContent" in line):
					if latest_ok_ts is None or ts >= latest_ok_ts:
						latest_ok_ts = ts

		if latest_err_ts is None:
			return None

		recovered_by_request = (latest_ok_ts is not None) and (latest_ok_ts > latest_err_ts)
		active_cooldown = (
			(not recovered_by_request)
			and (
				(latest_reset_epoch is not None and latest_reset_epoch > now_ts)
				or (latest_reset_epoch is None and (now_ts - latest_err_ts) <= 3600.0)
			)
		)
		if active_cooldown:
			resets_str = quota._fmt_epoch_iso(latest_reset_epoch) if latest_reset_epoch else ""
			detail = "Antigravity quota reached (429)" + (f" · resets {resets_str}" if resets_str else "")
			return {
				"remaining_pct": 0.0,
				"window": "rolling",
				"resets_at": resets_str,
				"source": "antigravity-log",
				"detail": detail,
			}
		# Recent 429 within last 24h that has already reset/recovered: surface context without falsely marking exhausted
		if (now_ts - latest_err_ts) <= 86400.0:
			ref_str = quota._fmt_epoch_iso(latest_reset_epoch or latest_err_ts)
			return {
				"recovered_note": f"Last 429 reset {ref_str} (active)",
				"last_reset_at": ref_str,
			}
		return None

	# ---- session discovery ----

	def _brain_dirs(self):
		"""Return the Antigravity `brain` folders that hold session transcripts (the environment override, else the existing ones under ~/.gemini)."""
		env = os.environ.get("ANTIGRAVITY_BRAIN_DIR") or os.environ.get("GEMINI_TRANSCRIPTS_DIR")
		if env:
			return [os.path.expanduser(env)]
		home = os.path.expanduser("~")
		out = []
		for sub in ("antigravity", "antigravity-ide", "antigravity-cli"):
			d = os.path.join(home, ".gemini", sub, "brain")
			if os.path.isdir(d):
				out.append(d)
		return out

	log_kind = "antigravity"

	def log_line(self, reader, raw, line):
		"""Entries of one line of a session of this provider (log search)."""
		h = reader.helpers
		st = reader.state
		if st.get("skip"):
			return
		if b'"USER_INPUT"' not in raw and b'"PLANNER_RESPONSE"' not in raw and b'"GENERIC"' not in raw:
			return
		calls = st.setdefault("calls", [])  # the tool calls which wait for their results, in order
		if b'"GENERIC"' in raw and not calls:
			return
		o = h.load(raw)
		t, ts, cwd = o.get("type"), o.get("created_at"), st.get("cwd", "")
		content = str(o.get("content") or "")
		if t == "GENERIC" and o.get("source") == "MODEL":
			if o.get("status") == "RUNNING" or not calls:
				return
			cmd = calls.pop(0)
			code = o.get("exit_code")
			if cmd and (code not in (0, None) or (h.TESTCMD.search(cmd) and h.TESTBAD.search(content[:200000]))):
				reader.failed(ts, cmd, content.split("Command output:", 1)[-1].replace("\r", ""), cwd, line, code)
		elif t == "PLANNER_RESPONSE":
			tools = o.get("tool_calls") or []
			st["calls"] = [reader.command(_log_command(x), cwd) for x in tools]
			if content.strip() and (st.get("agent") or not tools):
				reader.add("agent" if st.get("agent") else "master", ts, content, cwd, line)
		elif t == "USER_INPUT":
			m = _LOG_REQUEST.search(content)
			text = (m.group(1) if m else content).strip()
			job = h.BRIEF.search(text[:3000]) or _LOG_JOB.search(text[:600])
			if job:
				st["agent"] = True
				reader.take_job(job.group(1), cwd)
			elif not st.get("agent") and not text.startswith("/"):
				reader.add("author", ts, h.author_text(text), cwd, line)

	def log_sources(self):
		"""The transcripts, the full one where both exist."""
		out = []
		for brain in self._brain_dirs():
			for folder in glob.glob(os.path.join(glob.escape(brain), "*", ".system_generated", "logs")):
				full = os.path.join(folder, "transcript_full.jsonl")
				path = full if os.path.isfile(full) else os.path.join(folder, "transcript.jsonl")
				out.append((path, "antigravity"))
		return out

	def log_session_info(self, path, kept=None):
		"""Workspace folders, title and sub-agent mark of one conversation, from the app's summary database (read only)."""
		logs = os.path.dirname(path)
		conversation = os.path.dirname(os.path.dirname(logs))
		if os.path.basename(os.path.dirname(logs)) != ".system_generated" or os.path.basename(os.path.dirname(conversation)) != "brain":
			return None
		app = os.path.dirname(os.path.dirname(conversation))
		info = {"folders": [], "title": "", "sub": False, "known": False, "scripted": os.path.basename(app) == "antigravity-cli"}
		kept = {} if kept is None else kept
		if app not in kept:
			kept[app] = self._log_summaries(os.path.join(app, "conversation_summaries.db"))
		uris, title, parent = kept[app].get(os.path.basename(conversation), (None, None, None))
		try:
			uris = json.loads(uris or "[]")
			if isinstance(uris, list) and isinstance(title or "", str):
				folders = [folder for uri in uris for folder in self._log_folders(uri)]
				info.update(known=bool(folders) and all(folders), folders=folders, title=title or "", sub=bool(parent))
		except (ValueError, TypeError, AttributeError, RecursionError):
			pass	# a damaged row
		return info

	@staticmethod
	def _log_summaries(database):
		"""{conversation: (its workspaces as JSON, title, parent)}; a damaged row leaves the others readable."""
		try:
			with contextlib.closing(sqlite3.connect(pathlib.Path(database).as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
				c.text_factory = lambda data: data.decode("utf-8", "surrogateescape")
				return {row[0]: row[1:] for row in c.execute(
					"select conversation_id, workspace_uris, title, parent_conversation_id from conversation_summaries")}
		except (sqlite3.Error, ValueError):
			return {}

	def _log_folders(self, uri):
		"""The folder which URI names, and the one it names when `?` or `#` begin a part that is no path: both count for the exclusions."""
		folder = self._uri_folder(uri)
		plain = re.split("[?#]", uri, maxsplit=1)[0]
		return [folder] if plain == uri else [folder, self._uri_folder(plain)]

	def _uri_folder(self, uri):
		"""The folder a file URI names (`file:///c%3A/a%20b` too), as this system writes it; another address stays as it is."""
		if not isinstance(uri, str):
			raise ValueError("no address: %r" % (uri,))
		if uri[:5].lower() != "file:":
			return uri
		host, slash, path = uri[7:].partition("/") if uri[5:7] == "//" else ("", "", uri[5:])
		path = urllib.parse.unquote(slash + path)
		if self.P.PC.is_windows():
			drive = re.match(r"/?([A-Za-z]):", path)
			if drive:
				path = drive[1].upper() + path[drive.end(1):]
			elif host and host.lower() != "localhost":
				path = "//" + host + path
			path = path.replace("/", "\\")
		return path

	def native_agent_jobs(self, project_dir, now=None):
		"""Join recent Antigravity launch results to child logs in the same brain and project."""
		roots = [os.path.realpath(d) for d in self._brain_dirs() if os.path.isdir(d)]
		if not roots:
			return None
		now = time.time() if now is None else now
		project = os.path.realpath(project_dir)
		files = []
		for root in roots:
			for folder in self._native_entries(root, directories=True):
				cid = os.path.basename(folder)
				if not re.fullmatch(r"[\w-]{1,128}", cid):
					continue
				path = os.path.join(folder, ".system_generated", "logs", "transcript.jsonl")
				try:
					info = os.lstat(path)
					if stat.S_ISREG(info.st_mode) and info.st_mtime >= now - 86400 and os.path.realpath(path) == path:
						files.append((info.st_mtime, path, root, cid))
				except OSError:
					continue
		states, parents, logs = {}, {}, {}
		for modified, path, root, cid in sorted(files, reverse=True)[:64]:
			try:
				with open(path, "rb") as stream:
					first = json.loads(stream.readline(65536))
					cwd = first.get("cwd")	# agy 1.6.4 writes none: the launch result then names the project
					if (cwd is not None and (not os.path.isabs(cwd) or os.path.realpath(cwd) != project)
					        or first.get("conversationId", cid) != cid):
						continue
					start = max(0, stream.seek(0, 2) - 131072)
					stream.seek(start)
					lines = stream.read(131072).split(b"\n")
				if start:
					lines.pop(0)  # possibly partial record
				children, stamp, model = self._native_agy_records(lines, cid, cwd)
				active = (isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|\+00:00)", stamp)
				          and self._native_activity(stamp, modified, now))
				states[root, cid] = "RUNNING" if active else "UNKNOWN"
				logs[root, cid] = (cwd, model)
				for child, (role, spaces) in children.items():
					if child != cid:
						here = project in spaces
						parents.setdefault((root, child), {})[cid] = (here, role)
			except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
				continue
		jobs = []
		for key, found in parents.items():
			if key not in states or len(found) != 1:
				continue
			parent, (here, role) = next(iter(found.items()))
			cwd, model = logs[key]
			if not here and (cwd is None or logs[key[0], parent][0] is None):
				continue	# neither the logs nor the launch result place both in this project
			job = dict(provider=self.NAME, agent_id=key[1], parent=parent, state=states[key])
			job.update((k, v) for k, v in (("description", role), ("model", model)) if v)
			jobs.append(job)
		return jobs

	def _native_agy_records(self, lines, cid, cwd):
		"""Only consecutive results of unambiguous launch calls can identify children."""
		children = {}	# conversation id -> (role of the launch call, project folders of the launch result)
		pending = []	# the roles of the launch calls without a result yet
		stamp = model = None
		for line in lines:
			if not line.strip():
				continue
			stamp = None
			try:
				row = json.loads(line)
				if row.get("conversationId", cid) != cid or row.get("cwd", cwd) != cwd:
					pending = []
					continue
				if row.get("type") == "GENERIC" and pending:
					role = pending.pop(0)
					child, spaces = self._native_agy_launch(row.get("content"))
					if child:
						children[child] = (role, spaces)
					continue
				pending = []
				if row.get("type") != "PLANNER_RESPONSE":
					continue
				if isinstance(row.get("model"), str):
					model = row["model"]
				calls = row.get("tool_calls")
				if not isinstance(calls, list) or not calls or not all(isinstance(c.get("name"), str) and c["name"].strip() for c in calls):
					continue
				if all(c["name"] == "invoke_subagent" for c in calls):
					pending = [self._native_agy_role(c) for c in calls]
				stamp = row.get("created_at") or row.get("timestamp")
			except (ValueError, TypeError, AttributeError, RecursionError):
				pending = []
		return children, stamp, model

	def _native_agy_role(self, call):
		"""The short role of a launch call, "" without one. agy writes each argument of a transcript as JSON text."""
		args = call.get("args")
		role = args.get("Role") if isinstance(args, dict) else None
		if isinstance(role, str) and role.startswith('"'):
			try:
				role = json.loads(role)
			except ValueError:
				pass
		return " ".join(role.split())[:120] if isinstance(role, str) else ""

	def _native_agy_launch(self, result):
		"""(conversation id, real project folders) of the result of one launch call, a hook payload's or a transcript's; raises for
		another text."""
		if isinstance(result, str):
			text = re.sub(r"\A(?:(?:Created|Completed) At: [^\n]*\n)+", "", result)
			prefix = "Created the following subagent:"
			if text.startswith(prefix):	# agy adds a sentence after the object
				result = json.JSONDecoder().raw_decode(text[len(prefix):].lstrip())[0]
			else:
				result = json.loads(text)
		child = result.get("conversationId")
		if not (isinstance(child, str) and re.fullmatch(r"[0-9a-f-]{8,128}", child)):
			child = None
		uris = result.get("workspaceUris")
		spaces = {os.path.realpath(self._uri_folder(u)) for u in (uris if isinstance(uris, list) else ())
		          if isinstance(u, str) and u[:5].lower() == "file:"}
		return child, spaces

	def _subagent_ids(self, path):
		"""Find subagent conversationIds launched via invoke_subagent in an Antigravity transcript."""
		try:
			return list(reuse.kept(("gemini-subagents", path), reuse.stamp(path), lambda: self._read_subagent_ids(path)))
		except OSError:	# not kept: the next call reads again
			return []

	def _read_subagent_ids(self, path):
		"""The ids _subagent_ids() answers with; OSError when PATH cannot be read."""
		found = []
		with open(path, encoding="utf-8", errors="replace") as f:
			text = f.read()
		# Look for conversationId values returned after invoke_subagent (handles both raw JSON and JSON-escaped strings)
		for m in re.finditer(r'\\?"conversationId\\?"\s*:\s*\\?"([0-9a-f-]{8,})\\?"', text):
			cid = m.group(1)
			if cid not in found:
				found.append(cid)
		return found

	def _transcripts(self, brain_dirs):
		"""{conversation id: transcript} of BRAIN_DIRS; the last folder wins."""
		by_cid = {}
		for bdir in brain_dirs:
			for p in glob.glob(os.path.join(bdir, "*", ".system_generated", "logs", "transcript.jsonl")):
				cid = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(p))))
				by_cid[cid] = p
		return by_cid

	def discover(self, project_dir):
		"""Return the Antigravity session records of PROJECT_DIR (same shape as the claude provider's discover)."""
		sessions = []
		subagent_cids = set()
		brain_dirs = tuple(self._brain_dirs())
		by_cid = once.shared(("agy-transcripts", brain_dirs), lambda: self._transcripts(brain_dirs))	# the same for every project
		# Identify subagent transcripts referenced by parent conversations
		parent_subs = {}
		for cid, p in by_cid.items():
			if not self.P._file_mentions_project(p, project_dir):
				continue
			subs = [s for s in self._subagent_ids(p) if s != cid and s in by_cid]
			if subs:
				parent_subs[cid] = subs
				subagent_cids.update(subs)
		for cid, p in by_cid.items():
			if cid in subagent_cids:
				continue
			if not self.P._file_mentions_project(p, project_dir):
				continue
			files = [(p, "session")]
			for scid in parent_subs.get(cid, []):
				files.append((by_cid[scid], "agent:" + scid[:8]))
			try:
				mt = once.stat(p).st_mtime
			except OSError:
				mt = 0
			sessions.append({"provider": "gemini", "sid": cid, "main_path": p, "mtime": mt, "files": files})

		return sessions

	def prices_on(self, day):
		return _prices(day)

	# ---- open chats ----

	def live_chats(self, folders):
		"""Antigravity window chats and terminal agy chats: agy holds a lock on presence/<id>.lock while a chat is open, and
		conversation_summaries.db of the same folder gives title, workspace and state. One-shot runs are left out; sub-agents of an
		open chat are listed with it. A folder or database that is missing, locked or of another layout gives no rows."""
		import sqlite3	# loaded here: a provider loads without the database module
		home = os.environ.get("GEMINI_HOME") or os.path.join(os.path.expanduser("~"), ".gemini")
		found = {}
		for app, host in (("antigravity", "Antigravity window"), ("antigravity-ide", "Antigravity IDE"), ("antigravity-cli", "terminal agy")):
			base = os.path.join(home, app)
			held = [os.path.basename(p)[:-5] for p in glob.glob(os.path.join(glob.escape(base), "presence", "*.lock")) if self.P.PC.lock_held(p)]
			if not held:
				continue
			try:
				uri = pathlib.Path(base, "conversation_summaries.db").resolve().as_uri() + "?mode=ro"
				with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0.5)) as db:
					rows = db.execute("SELECT conversation_id, title, preview, status, workspace_uris, last_modified_time, parent_conversation_id,"
					                  " non_top_level, not_fully_idle FROM conversation_summaries WHERE conversation_id IN (%s)"
					                  % ",".join("?" * len(held)), held).fetchall()
					children = db.execute("SELECT conversation_id, title, agent_name, status, last_modified_time, parent_conversation_id,"
					                      " not_fully_idle FROM conversation_summaries WHERE parent_conversation_id IN (%s)"
					                      % ",".join("?" * len(held)), held).fetchall()
			except (sqlite3.Error, OSError, ValueError):
				continue
			for sid, title, preview, status, uris, modified, parent, nested, busy in rows:
				try:
					if parent or nested:
						continue
					paths = [self._uri_folder(u) for u in json.loads(uris)]
					project = next((key for path in paths for key, folder in folders.items() if self.P.cwd_belongs(path, folder)), None)
					if project is None:
						continue
					last = self._chat_time(modified)
				except (ValueError, TypeError, OSError):
					continue
				found[sid] = {"sid": sid, "name": self._chat_name(title or preview or sid), "host": host, "model": self._chat_model(base, sid),
				              "last": last, "working": self._chat_busy(status, busy), "project_id": project,
				              "agents": self._chat_agents(base, sid, [c for c in children if c[5] == sid])}
		return list(found.values())

	@staticmethod
	def _chat_time(modified):
		"""Epoch seconds of a last_modified_time of the summaries; raises ValueError for another text."""
		return datetime.datetime.fromisoformat(str(modified).replace("Z", "+00:00")).timestamp()

	@staticmethod
	def _chat_name(text):
		"""TEXT as one printable line of at most 60 characters."""
		return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())[:60]

	@staticmethod
	def _chat_busy(status, not_fully_idle):
		return bool(not_fully_idle) or str(status).endswith(("_RUNNING", "_BUSY", "_CANCELING"))

	def _chat_agents(self, base, parent, rows):
		"""The sub-agents of chat PARENT from their summary ROWS, those of the last day or still working, oldest first. The role
		comes from the launch calls at the end of the parent's transcript."""
		if not rows:
			return []
		try:
			with open(os.path.join(base, "brain", parent, ".system_generated", "logs", "transcript.jsonl"), "rb") as f:
				start = max(0, f.seek(0, os.SEEK_END) - 262144)
				f.seek(start)
				lines = f.read().split(b"\n")[1 if start else 0:]
			roles = {child: role for child, (role, _) in self._native_agy_records(lines, parent, None)[0].items()}
		except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
			roles = {}
		agents = []
		for sid, title, kind, status, modified, _, busy in rows:
			try:
				last = self._chat_time(modified)
			except (ValueError, TypeError, OSError):
				continue
			working = self._chat_busy(status, busy)
			if working or time.time() - last < 86400:
				agents.append({"sid": sid, "name": self._chat_name(roles.get(sid) or title or kind or sid[:8]),
				               "model": self._chat_model(base, sid), "working": working, "last": last})
		return sorted(agents, key=lambda a: a["last"])

	@staticmethod
	def _chat_model(base, sid):
		"""The model of the last answer in the end of the transcript of chat SID, or ""."""
		try:
			with open(os.path.join(base, "brain", sid, ".system_generated", "logs", "transcript.jsonl"), "rb") as f:
				f.seek(max(0, f.seek(0, os.SEEK_END) - 65536))
				lines = f.read().decode("utf-8", "replace").splitlines()
		except OSError:
			return ""
		for line in reversed(lines):
			try:
				record = json.loads(line)
			except ValueError:
				continue
			if isinstance(record, dict) and record.get("type") == "PLANNER_RESPONSE" and record.get("model"):
				return GeminiProvider._chat_name(record["model"])
		return ""

	# ---- hook wire format ----

	def detect_protocol(self, data):
		"""Return "antigravity" when the hook payload DATA has the Antigravity shape, else None."""
		if "toolCall" in data or "hookEventName" in data or "conversationId" in data or "workspacePaths" in data or data.get("hook_event_name") == "PreInvocation":
			return "antigravity"
		return None

	def normalize(self, proto, data, norm):
		"""Fill the Claude-style keys of NORM from the Antigravity payload DATA (PROTO "antigravity"); returns NORM, None for another PROTO."""
		if proto != "antigravity":
			return None
		tc = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
		raw_tool = tc.get("name") or data.get("tool_name") or ""
		raw_args = next((a for a in (tc.get("args"), data.get("tool_input")) if isinstance(a, dict)), {})
		canon = self.P.canonical_tool_name(raw_tool)
		inp = dict(raw_args)
		if raw_tool == "run_command":
			inp.setdefault("command", raw_args.get("CommandLine") or "")
		elif raw_tool in ("edit_file", "write_file", "read_file"):
			inp.setdefault("file_path", raw_args.get("Path") or "")
		elif raw_tool == "invoke_subagent":
			inp.setdefault("subagent_type", raw_args.get("TypeName") or "")
			inp.setdefault("prompt", raw_args.get("Prompt") or "")
			inp.setdefault("description", raw_args.get("Role") or "")
			if "result" in data:	# after the call only: the brief check before it keeps the arguments as before
				inp.setdefault("model", raw_args.get("Model") or "")
				try:
					child = self._native_agy_launch(data.get("result"))[0]
				except (ValueError, TypeError, AttributeError, RecursionError):
					child = None
				if child:
					norm.setdefault("tool_response", {"agentId": child})
		if canon:
			norm["tool_name"] = canon
			norm["raw_tool_name"] = raw_tool
			norm["tool_input"] = inp
		if "transcriptPath" in data:
			norm.setdefault("transcript_path", data.get("transcriptPath"))
		sid = str(norm.get("session_id") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "")
		if sid:
			norm["session_id"] = sid
			if not norm.get("transcript_path") and sid not in (".", "..") and os.path.basename(sid) == sid and not os.path.splitdrive(sid)[0]:
				for brain in self._brain_dirs():
					path = os.path.join(brain, sid, ".system_generated", "logs", "transcript.jsonl")
					if os.path.isfile(path):
						norm["transcript_path"] = path
						break
		if "lastUserInput" in data:
			norm.setdefault("prompt", data.get("lastUserInput"))
		if "continuationActive" in data:
			norm.setdefault("stop_hook_active", bool(data.get("continuationActive")))
		if "hookEventName" in data:
			norm.setdefault("hook_event_name", data.get("hookEventName"))
		return norm

	def hook_agent_id(self, data):
		"""The conversation id of an Antigravity sub-agent: its payloads name another conversation as the root one. "" for the root
		conversation and for a payload without rootConversationId (older agy)."""
		cid, root = data.get("conversationId"), data.get("rootConversationId")
		return cid if isinstance(cid, str) and isinstance(root, str) and root and cid != root else ""

	def emit_pre_tool(self, protocol, denied_reason=None, allow_reason=None, default_decision="allow"):
		"""Answer a PreToolUse hook in the Antigravity format; returns the exit code (0)."""
		if denied_reason:
			print(json.dumps({"decision": "deny", "reason": denied_reason}))
		else:
			decision = default_decision if default_decision in ("allow", "ask", "force_ask") else "allow"
			out = {"decision": decision}
			if allow_reason:
				out["reason"] = allow_reason
			print(json.dumps(out))
		return 0

	def emit_post_tool_noop(self, protocol):
		"""Answer a PostToolUse hook with nothing to say: `{}`. Returns 0."""
		if protocol == "antigravity":
			print("{}")
		return 0

	def emit_context(self, protocol, event_name, text):
		"""Emit injected context in the Antigravity format."""
		if protocol != "antigravity":
			return super().emit_context(protocol, event_name, text)
		if not text:
			print("{}")
			return 0
		print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}))
		return 0

	def emit_stop(self, protocol, text, block=False):
		"""Emit a Stop-hook reminder in the Antigravity format."""
		if protocol != "antigravity":
			return super().emit_stop(protocol, text, block)
		if not text:
			print("{}")
			return 0
		print(json.dumps({"decision": "continue", "reason": text}))
		return 0

	# ---- nudges queued for the next PreInvocation (Antigravity has no way to inject text after a tool call) ----

	def repeat_invocation(self, protocol, data):
		"""True for an Antigravity PreInvocation after the first model call of a turn (invocationNum != 0)."""
		return protocol == "antigravity" and str(data.get("invocationNum") or 0).strip() != "0"

	def shell_default(self, protocol, data, config):
		"""Return config "antigravity_shell_default" for an Antigravity run_command call, else None."""
		if protocol == "antigravity" and data.get("raw_tool_name") == "run_command" and config.get("antigravity_shell_default"):
			return str(config["antigravity_shell_default"])
		return None

	def _nudge_text(self, x):
		"""Entry -> message; old plain-string entries and new {"ts", "msg"} entries are both readable."""
		return x.get("msg") if isinstance(x, dict) else x

	def _nudge_fresh(self, x, now, ttl):
		"""Plain strings (no timestamp) are kept; entries older than TTL are dropped."""
		return not isinstance(x, dict) or (isinstance(x.get("ts"), (int, float)) and now - x["ts"] <= ttl)

	def queue_nudge(self, state_dir, session_id, msg, max_per_session=5, ttl=None, now=None):
		"""Queue a short PostToolUse nudge for Antigravity to inject on the next PreInvocation (entries expire after TTL seconds, default 2 h)."""
		if not state_dir or not msg:
			return
		sid = str(session_id or "default")
		nf = os.path.join(state_dir, "pending-nudges.json")
		now = time.time() if now is None else now
		ttl = self.P.NUDGE_TTL_SECONDS if ttl is None else ttl

		def add(st):
			"""Add the nudge to the session's list in the locked state ST."""
			items = st.get(sid)
			if not isinstance(items, list):
				items = []
			items = [x for x in items if self._nudge_fresh(x, now, ttl)]
			if msg not in [self._nudge_text(x) for x in items]:
				items.append({"ts": now, "msg": msg})
			st[sid] = items[-max_per_session:]
			if len(st) > 25:
				for old_k in list(st.keys())[:-25]:
					st.pop(old_k, None)
		self.P.locked_json_update(nf, add)

	def pop_nudges(self, state_dir, session_id, ttl=None, now=None):
		"""Pop and return any queued PostToolUse nudges for SESSION_ID (list of strings); nudges older than TTL (default 2 h) are dropped."""
		if not state_dir:
			return []
		sid = str(session_id or "default")
		nf = os.path.join(state_dir, "pending-nudges.json")
		now = time.time() if now is None else now
		ttl = self.P.NUDGE_TTL_SECONDS if ttl is None else ttl
		if not os.path.exists(nf):
			return []
		taken = []

		def take(st):
			"""Take the session's list out of the locked state ST (None = nothing to write)."""
			if sid not in st:
				return None
			taken.append(st.pop(sid))
			return st
		sf = self.P.PC.state_files()
		try:
			sf.update_json(nf, take, wait=sf.HOOK_WAIT, fsync=False, tag="damaged")	# raises without the lock: the nudges stay queued
		except Exception:
			return []
		items = taken[0] if taken and isinstance(taken[0], list) else []
		return [str(self._nudge_text(x)) for x in items if x and self._nudge_fresh(x, now, ttl) and self._nudge_text(x)]

	# ---- transcripts ----

	def sniff_record(self, r):
		"""Return "antigravity" when the transcript record R has an Antigravity shape, else None."""
		if "step_index" in r or r.get("type") in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC"):
			return "antigravity"
		return None

	def ctx_from_record(self, fmt, r, main_only):
		"""Last-request context tokens from the Antigravity record R: a 1-tuple, or None."""
		if r.get("type") == "PLANNER_RESPONSE" and (r.get("input_tokens") or r.get("cache_read_tokens")):
			return (int(r.get("input_tokens") or 0) + int(r.get("cache_read_tokens") or 0),)
		return None

	def model_from_record(self, fmt, r, main_only):
		"""Model id of an Antigravity planner response: a 1-tuple, or None."""
		if isinstance(r, dict) and r.get("model") and fmt == "antigravity" and r.get("type") == "PLANNER_RESPONSE":
			return (str(r["model"]),)
		return None

	def ts_from_record(self, fmt, r, main_only):
		"""UTC epoch seconds of the model turn in the record R: a 1-tuple, or None."""
		if r.get("type") == "PLANNER_RESPONSE" and (r.get("input_tokens") or r.get("cache_read_tokens")):
			return (self.P._iso_to_epoch(r.get("created_at") or r.get("timestamp")),)
		return None

	def _compaction_row(self, r):
		"""A CHECKPOINT row (agy compacted) as (True, detail), a model request as (False, its context tokens), else None."""
		if r.get("type") == "CHECKPOINT":
			return True, self._compaction_detail(r.get("created_at"))
		tokens = self.ctx_from_record("antigravity", r, False)
		return (False, tokens[0]) if tokens else None

	def compaction_events(self, project_dir, session_id, path=None, log_path=None):
		"""List the CHECKPOINT rows of the Antigravity transcript; sizes come from the requests around them and are approximate."""
		if not (path and os.path.isabs(path)):
			path = self._agy_transcript(session_id)
		agy = path and os.path.normpath(path).split(os.sep)[-3:-1] == [".system_generated", "logs"]	# not another host's file
		rows = self._compaction_records(path, self._compaction_row) if agy else None
		if rows is None:
			return super().compaction_events(project_dir, session_id, log_path=log_path)
		events, last, waiting = [], None, []
		for boundary, value in rows:
			if boundary:
				events.append(dict(value, pre_tokens=last))
				waiting.append(events[-1])
			else:
				last = value
				for event in waiting:
					event["post_tokens"] = last
				waiting = []
		for event in events:
			event["approximate"] = event["pre_tokens"] is not None or event["post_tokens"] is not None
		return self.mark_self_compactions(events, log_path, session_id)

	def _agy_transcript(self, session_id):
		"""The Antigravity transcript of SESSION_ID in one of the brain folders, or None."""
		if not session_id or os.path.basename(session_id) != session_id or session_id in (".", ".."):
			return None
		paths = (os.path.join(brain, session_id, ".system_generated", "logs", "transcript.jsonl") for brain in self._brain_dirs())
		return next((p for p in paths if os.path.isfile(p)), None)

	def compaction_transcript(self, project_dirs, session_id):
		"""The Antigravity transcript of the session, when it names one of the project folders."""
		path = self._agy_transcript(session_id)
		return path if path and any(self.P._file_mentions_project(path, d) for d in project_dirs) else None

	def text_from_record(self, fmt, r, main_only=False):
		"""Assistant text of the record R: a 1-tuple, or None."""
		if r.get("type") == "PLANNER_RESPONSE" and r.get("content"):
			return (str(r["content"]),)
		return None

	def transcript_agent_id(self, path):
		"""Return ID of a path ID/transcript.jsonl, excluding Antigravity brain logs."""
		folder, name = os.path.split(path)
		parent, agent_id = os.path.split(folder)
		if agent_id == "logs" and os.path.basename(parent) == ".system_generated":
			return ""
		return agent_id if os.path.splitext(name)[0] == "transcript" else ""

	def parse_events(self, fmt, path, include_timing=False, include_agents=False):
		"""Return the normalized events of an Antigravity transcript.jsonl (the flags do not apply)."""
		if fmt == "antigravity":
			return self._parse_antigravity(path)
		return []

	def _unquote_arg(self, v):
		"""Return V without the JSON quoting Antigravity puts around string arguments."""
		if isinstance(v, str) and len(v) >= 2 and v[0] == '"' and v[-1] == '"':
			try:
				return json.loads(v)
			except Exception:
				return v[1:-1]
		return v

	def _clean_agy_args(self, args):
		"""Return the Antigravity tool arguments ARGS with every string value unquoted ({} for a non-dict)."""
		if not isinstance(args, dict):
			return {}
		return {k: self._unquote_arg(v) for k, v in args.items()}

	def _parse_antigravity(self, path):
		"""Return the list of normalized events of an Antigravity transcript.jsonl for session-stats.py (empty when unreadable)."""
		events = []
		pending_calls = []  # queue of (name, args, ts) awaiting GENERIC result steps
		try:
			f = open(path, encoding="utf-8", errors="replace")
		except OSError:
			return events
		with f:
			for line in f:
				try:
					r = json.loads(line)
				except ValueError:
					continue
				if not isinstance(r, dict):
					continue
				ts = r.get("created_at") or r.get("timestamp")
				rtype = r.get("type")
				if rtype == "PLANNER_RESPONSE":
					calls = []
					for tc in r.get("tool_calls") or []:
						if not isinstance(tc, dict):
							continue
						raw_name = tc.get("name") or ""
						canon = self.P.canonical_tool_name(raw_name)
						args = self._clean_agy_args(tc.get("args"))
						if raw_name == "run_command":
							args.setdefault("command", args.get("CommandLine") or "")
						elif raw_name in ("read_file", "edit_file", "write_file"):
							args.setdefault("file_path", args.get("Path") or "")
						elif raw_name == "invoke_subagent":
							args.setdefault("prompt", args.get("Prompt") or "")
							args.setdefault("description", args.get("Role") or "")
						calls.append((canon, args))
						pending_calls.append((canon, args, ts))
					events.append({
						"kind": "request",
						"ts": ts,
						"model": r.get("model") or "",
						"input": int(r.get("input_tokens") or 0),
						"cache_read": int(r.get("cache_read_tokens") or 0),
						"cache_creation": 0,
						"output": int(r.get("output_tokens") or 0),
						"tool_uses": calls,
					})
				elif rtype == "GENERIC" and pending_calls:
					canon, args, t_use = pending_calls.pop(0)
					content = r.get("content") or ""
					events.append({
						"kind": "tool_result",
						"ts": ts,
						"t_use": t_use,
						"tool": canon,
						"args": args,
						"chars": len(content) if isinstance(content, str) else len(json.dumps(content)),
					})
		return events


PROVIDER = GeminiProvider()
