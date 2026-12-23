#!/usr/bin/env python3
"""Kimi Code CLI (kimi-code): local detection, account quota and non-interactive agent jobs."""
import hashlib
import json
import math
import os
import re
import subprocess
import sys

from provider_base import Provider
from smk.session import identity


class KimiProvider(Provider):
	"""The Kimi provider."""

	NAME = "kimi"
	LABEL = "Kimi Code"
	CHART_LABEL = LABEL
	ALIASES = ("kimi-code", "kimi.ai")
	BINS = ("kimi",)
	DIRS = ("$KIMI_CODE_HOME", "~/.kimi-code")
	ENVS = ("KIMI_CODE_HOME", "KIMI_CODE_SESSION_ID", "KIMI_MODEL_NAME")
	SIGN_IN_ENVS = ("KIMI_MODEL_API_KEY",)
	SESSION_ENVS = ("KIMI_CODE_SESSION_ID",)
	SESSION_ID_ENVS = SESSION_ENVS
	LOGIN_COMMAND = "kimi login"
	QUOTA_CACHE = ("kimi-quota-cache.json", "kimi", 300)
	QUOTA_HINT = "Kimi Code /usage shows the plan allowance. Sign in with kimi login to enable account readings."
	SUBAGENT_CLI = "kimi -p"
	PROJECT_DIRS = (".kimi-code", ".agents")
	INSTRUCTION_FILES = ("AGENTS.md",)
	SKILL_PATH = ".kimi-code/skills/handover-session-master/SKILL.md"
	SKILL_LABEL = LABEL
	TIERS = dict.fromkeys(("top", "mid", "light", "deep"), "default")
	KNOWN_MODELS = ("default", "kimi-code/k3", "kimi-code/kimi-for-coding", "kimi-code/kimi-for-coding-highspeed")
	MODEL_KEYWORDS = ("kimi", "moonshot")
	COMPACT_COMMAND = "/compact"
	SELF_COMPACT_REASON = "not possible yet: the kit does not call the Kimi server (session compact)"
	MODEL_SWITCH_COMMAND = "/model"
	DEFAULT_RULE = {"complexity": "medium", "instructions": "Code editing, repository search and test execution."}
	AGENT_STARTUP = "response"
	AGENT_SESSION_KEY = "SESSION"
	AGENT_OUTPUTS = ("kimi.stderr.log",)

	def detect_cmd(self, n, tail, stem):
		"""Recognize the executable and the Node/Bun scripts used by kimi-code."""
		if n in ("kimi", "kimi-code"):
			return True
		return n in ("node", "bun") and (stem in ("kimi", "kimi-code") or
		       any(re.search(r"/(?:@moonshot-ai/)?kimi-code/", path) for path in tail))

	def selected_model(self):
		"""Read just the root model alias; never return provider credentials."""
		home = os.path.expanduser(os.environ.get("KIMI_CODE_HOME") or "~/.kimi-code")
		try:
			with open(os.path.join(home, "config.toml"), encoding="utf-8-sig") as f:
				for line in f:
					if line.lstrip().startswith("["):
						break
					match = re.fullmatch(r"""\s*default_model\s*=\s*(['"])([a-zA-Z0-9_./:-]+)\1\s*(?:#.*)?""", line.strip())
					if match:
						return match.group(2)
		except (OSError, UnicodeError):
			pass
		return ""

	def _quota_endpoint(self, home):
		"""Resolve the managed account's regional URL and OAuth token slot as the CLI does."""
		default_url = "https://api.kimi.com/coding/v1"
		default_host = "https://auth.kimi.com"
		base, oauth_host = default_url, default_host
		section = ""
		try:
			with open(os.path.join(home, "config.toml"), encoding="utf-8-sig") as f:
				for line in f:
					line = line.strip()
					if line.startswith("["):
						section = line.split("#", 1)[0].strip().replace("'", '"')
					match = re.fullmatch(r"""(base_url|oauth_host)\s*=\s*(['"])([^'"\s]+)\2\s*(?:#.*)?""", line)
					if not match:
						continue
					if section == '[providers."managed:kimi-code"]' and match[1] == "base_url":
						base = match[3]
					elif section == '[providers."managed:kimi-code".oauth]' and match[1] == "oauth_host":
						oauth_host = match[3]
		except FileNotFoundError:
			pass
		env_base = os.environ.get("KIMI_CODE_BASE_URL")
		env_host = os.environ.get("KIMI_CODE_OAUTH_HOST", os.environ.get("KIMI_OAUTH_HOST"))
		if env_base is not None or env_host is not None:
			base = env_base if env_base is not None else base
			oauth_host = env_host if env_host is not None else default_host
		base, oauth_host = base.rstrip("/"), oauth_host.rstrip("/")
		if base not in (default_url, "https://api.kimi.ai/coding/v1") or oauth_host not in (default_host, "https://auth.kimi.ai"):
			return None
		key = "kimi-code"
		if (base, oauth_host) != (default_url, default_host):
			scope = json.dumps({"oauthHost": oauth_host, "baseUrl": base}, separators=(",", ":"))
			key += "-env-" + hashlib.sha256(scope.encode("utf-8")).hexdigest()[:16]
		return base + "/usages", os.path.join(home, "credentials", key + ".json")

	def _request_quota(self, quota, now):
		"""Read only the cached OAuth access token; never refresh or modify CLI credentials."""
		home = os.path.expanduser(os.environ.get("KIMI_CODE_HOME") or "~/.kimi-code")
		source = "kimi-code-usage"
		try:
			endpoint = self._quota_endpoint(home)
			if endpoint is None:
				return None, []
			url, path = endpoint
			with open(path, encoding="utf-8") as f:
				credential = json.load(f)
			token = credential.get("access_token") if isinstance(credential, dict) else None
			expires = credential.get("expires_at") if isinstance(credential, dict) else None
			if (not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token) or
			    type(expires) not in (int, float) or not math.isfinite(expires) or expires <= now or credential.get("revoked_reason_code")):
				return self.login_required(source), []
		except (OSError, ValueError, RecursionError, OverflowError):
			return self.login_required(source), []
		import http.client	# here: no other command pays for the network modules
		import urllib.error
		import urllib.request

		class _NoRedirect(urllib.request.HTTPRedirectHandler):
			"""Redirect handler that refuses every redirect."""
			def redirect_request(self, req, fp, code, msg, headers, newurl):
				"""Follow no redirect."""
				return None

		try:
			request = urllib.request.Request(url, headers={"Accept": "application/json"})
			request.add_unredirected_header("Authorization", "Bearer " + token)
			with urllib.request.build_opener(_NoRedirect()).open(request, timeout=5) as response:
				return self._parse_quota(quota, json.load(response), now)
		except urllib.error.HTTPError as ex:
			ex.close()
			return (self.login_required(source), []) if ex.code in (401, 403) else (None, [])
		except (OSError, ValueError, RecursionError, http.client.HTTPException):
			return None, []

	def _parse_quota(self, quota, data, now):
		"""Normalize plan limits from /usages; monthly code usage is part of the monthly total."""
		usages = data.get("usages") if isinstance(data, dict) else None
		if not isinstance(usages, dict):
			return None, []
		windows, resets = [], []
		for key, label in (("limit_5h", "5h"), ("limit_7d", "weekly"), ("limit_month_total", "monthly")):
			entry = usages.get(key)
			if not isinstance(entry, dict) or isinstance(entry.get("used_ratio"), bool):
				continue
			try:
				ratio = float(entry.get("used_ratio"))
				if not math.isfinite(ratio) or ratio < 0:
					continue
				reset_value = entry.get("reset_time")
				reset = quota._parse_iso_epoch(reset_value)
				if reset_value not in (None, "") and reset is None:
					continue
				if reset is not None and (not math.isfinite(reset) or reset <= now):
					continue
			except (TypeError, ValueError, OverflowError, OSError):
				continue
			used = round(min(1.0, ratio) * 100, 1)
			remaining = round(100 - used, 1)
			reset_text = quota._fmt_epoch_iso(reset)
			detail = f"{label}: {remaining:g}% left" + (f" (resets {reset_text})" if reset_text else "")
			windows.append({"window": label, "used_pct": used, "remaining_pct": remaining, "resets_at": reset_text,
			                "resets_epoch": reset, "detail": detail})
			if reset is not None:
				resets.append(reset)
		if not windows:
			return None, []
		best = min(windows, key=lambda w: w["remaining_pct"])
		return dict(best, source="kimi-code-usage", windows=windows, reading_at=now,
		            detail=" · ".join(w["detail"] for w in windows)), resets

	def _cached_quota(self, path, quota, now, ttl):
		"""Return whether the cached quota is still fresh, and its probe while it may still be used."""
		data = self.P.PC.state_files().read_json(path, default={}, kind=dict)
		try:
			age, probe = now - data["fetched_at"], data.get("probe")
			if not self.quota_resets_ok(data, now):
				return False, None
			return 0 <= age < ttl, probe if 0 <= age < quota._cache_limit(ttl) and isinstance(probe, dict) else None
		except (KeyError, TypeError, ValueError):
			return False, None

	def quota_live(self, quota, state_dir, config, now, force_refresh=False):
		"""Cache normalized limits for dashboard and delegation checks, with no HTTP in hooks."""
		if not state_dir:
			return None
		name, prefix, default = self.QUOTA_CACHE
		try:
			ttl = max(0, min(300, float(((config or {}).get("provider_quotas") or {}).get(prefix + "_cache_ttl_seconds", default))))
		except (TypeError, ValueError, AttributeError):
			ttl = default
		path = os.path.join(state_dir, name)
		recent, probe = self._cached_quota(path, quota, now, ttl)
		if quota.cache_only() or (recent and not force_refresh):
			return probe
		if not self.P.detect_provider_available(self.NAME):
			return None
		try:
			with self.P.PC.state_files().locked(path, wait=0.05):
				recent, probe = self._cached_quota(path, quota, now, ttl)
				if recent and not force_refresh:
					return probe
				probe, resets = self._request_quota(quota, now)
				self.P.write_atomic(path, json.dumps({"fetched_at": now, "probe": probe, "reset_epochs": resets, "error": probe is None}))
				return probe
		except OSError:
			return None

	def agent_command(self, config, root, work, index, report, model=None, effort=None):
		"""Prompt mode uses auto permissions implicitly; default uses the CLI's configured model."""
		args = ["kimi", "--output-format", "stream-json", "--add-dir", work, "--add-dir", index]
		if model and model != "default":
			args += ["-m", model]
		return args

	def agent_resume(self, args, session, effort):
		"""Resume the saved session by ID, independent of the latest session in the directory."""
		return args + ["-S", session]

	def agent_extra(self, args, extra):
		"""Allow additional workspace and skill directories while retaining the launcher's session and output options."""
		pending = False
		for arg in extra:
			if pending and arg and not arg.startswith("-"):
				pending = False
				continue
			flag, sep, value = arg.partition("=")
			if pending or flag not in ("--skills-dir", "--add-dir") or (sep and not value):
				raise ValueError(f"unsupported Kimi launch option {arg!r}")
			pending = not sep
		if pending:
			raise ValueError("missing Kimi directory argument")
		return args + extra

	@staticmethod
	def _response(lines):
		"""Return the final plain assistant reply and the session ID from the trailing resume hint."""
		answer, session = None, None
		for line in lines:
			if not line.strip() or line.startswith("session-master: "):	# the launcher's own line
				continue
			row = json.loads(line)
			if not isinstance(row, dict):
				raise ValueError("invalid Kimi stream record")
			if row.get("role") == "assistant" and not row.get("tool_calls") and isinstance(row.get("content"), str):
				answer = row["content"]
			if row.get("role") == "meta" and row.get("type") == "session.resume_hint":
				sid = identity.normalize_session_id(row.get("session_id"))
				if not sid or (session and sid != session):
					raise ValueError("invalid or changed Kimi session ID")
				session = sid
		if answer is not None:
			answer.encode("utf-8")
		return answer, session

	def recover_session(self, work):
		"""Recover the saved session ID from a previous prompt-mode stream."""
		path = work / "kimi.log"
		if not path.is_file():
			return {}
		with path.open(encoding="utf-8") as lines:
			_, session = self._response(lines)
		return {"agent_id": session} if session else {}

	def agent_calls(self, lines):
		"""Yield the function calls in assistant records, ignoring tool results and diagnostics."""
		for line in lines:
			try:
				row = json.loads(line)
			except ValueError:
				continue
			if not isinstance(row, dict) or row.get("role") != "assistant":
				continue
			calls = row.get("tool_calls")
			for call in calls if isinstance(calls, list) else ():
				function = call.get("function") if isinstance(call, dict) else None
				if not isinstance(function, dict) or not isinstance(function.get("name"), str):
					continue
				try:
					args = json.loads(function.get("arguments", "{}"))
				except (ValueError, TypeError):
					continue
				if isinstance(args, dict):
					yield function["name"], args

	def run_agent(self, args, root, env, prompt, report, log, status, kind, session, record, deadline, check_quota, stop):
		"""Run one prompt using the shared worker deadline and parse only the structured stdout."""
		message = f"Read the instructions in {prompt} and carry them out."
		if status:
			message += f" The job status file is {status}."
			if not self.P.PC.path_under(self.P.PC.path_key(status), self.P.PC.path_key(str(root))):
				args += ["--add-dir", os.path.dirname(status)]
		args += ["-p", message]
		pc = self.P.PC
		with log.open("ab") as out, (log.parent / self.AGENT_OUTPUTS[0]).open("wb") as err:
			try:
				with pc.owned_process(args, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err) as proc:
					record(worker_pid=proc.pid)
					rc = pc.wait_worker(proc, deadline, stop)
			except subprocess.TimeoutExpired:
				print("kimi: time limit reached, worker exited", file=sys.stderr)
				return 124, {}, {"status": "TIMEOUT"}
		try:
			with log.open(encoding="utf-8") as lines:
				answer, sid = self._response(lines)
			if session and sid and sid != session:
				raise ValueError("changed Kimi session ID")
		except ValueError:
			print("kimi: invalid stream JSON or session ID", file=sys.stderr)
			return rc or 1, {}, {"status": "BROKEN_JSON"}
		observed = {"agent_id": sid} if sid else {}
		if observed:
			record(**observed)
		if answer is not None:
			self.P.write_atomic(str(report), answer.encode("utf-8"))
		if rc == 0 and (not sid or not answer or not answer.strip()):
			print("kimi: missing final reply or session ID", file=sys.stderr)
			return 1, observed, {"status": "BROKEN_JSON"}
		return rc, observed, {"status": "FAILED" if rc else "SUCCESS"}


PROVIDER = KimiProvider()
