#!/usr/bin/env python3
"""Content-free, provider-neutral Session Master health observations."""

import datetime
import hashlib
import importlib.util
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping

SCHEMA_VERSION = 1
MAX_EVENTS = 1000
RETENTION_DAYS = 30
LAST_SEEN_INTERVAL_SECONDS = 60
_RUN_ID = str(uuid.uuid4())
_PROVIDER_ADAPTERS = {}
_KIT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_providers():
	"""Import providers.py from the kit folder."""
	path = os.path.join(_KIT_DIR, "providers.py")
	spec = importlib.util.spec_from_file_location("smk_host_telemetry_providers", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


P = _load_providers()


class TelemetryAdapter:
	"""Optional provider capability adapter. Methods return only explicitly exposed metadata."""

	def host_identity(self):
		"""Return the host identity this adapter knows (default: None)."""
		return None

	def lifecycle_signal(self, event, payload):
		"""Return the lifecycle signal this adapter reports for EVENT (default: None)."""
		return None


def register_provider_adapter(provider, adapter):
	"""Register an optional provider-specific capability adapter."""
	if provider not in P.PROVIDERS:
		raise ValueError("unknown provider")
	_PROVIDER_ADAPTERS[provider] = adapter


def _adapter_for(provider):
	"""Return the telemetry adapter registered for PROVIDER, or None."""
	return _PROVIDER_ADAPTERS.get(provider)


def _store_dir(project_dir=None):
	"""Return the host-telemetry store folder: the test override folder, else <state_dir>/host-telemetry of PROJECT_DIR (default: this kit's project)."""
	# The environment override is intended for isolated tests. Production uses the configured shared kit state.
	test_dir = os.environ.get("SMK_HOST_TELEMETRY_CACHE_DIR")
	if test_dir:
		return os.path.abspath(os.path.expanduser(test_dir))
	project = project_dir or os.path.dirname(_KIT_DIR)
	project = os.path.abspath(os.path.expanduser(project))
	config_path = os.path.join(project, "session-master-kit", "session-master-config.json")
	if not os.path.isfile(config_path):	# older name, still read
		config_path = os.path.join(project, "session-master-kit", "session-master.json")
	configured = None
	try:
		with open(config_path, encoding="utf-8") as f:
			config = json.load(f)
		configured = config.get("state_dir") if isinstance(config, dict) else None
	except (OSError, ValueError):
		pass
	if not isinstance(configured, str) or not configured.strip():
		configured = None
	base = os.path.normpath(os.path.join(project, os.path.expanduser(configured))) if configured else os.path.join(project, "session-master-kit", ".state")
	return os.path.join(base, "host-telemetry")


def _db_path(store_dir):
	"""Return the telemetry database path in STORE_DIR."""
	return os.path.join(store_dir, "telemetry.sqlite3")


def _secure_store(store_dir):
	"""Restrict the permissions of STORE_DIR to the owner (best effort)."""
	try:
		os.chmod(store_dir, 0o700)
	except OSError:
		pass
	for suffix in ("", "-wal", "-shm"):
		try:
			os.chmod(_db_path(store_dir) + suffix, 0o600)
		except OSError:
			pass


def _connect(store_dir):
	"""Open (and create) the telemetry database in STORE_DIR."""
	os.makedirs(store_dir, mode=0o700, exist_ok=True)
	_secure_store(store_dir)
	old_umask = os.umask(0o077)
	try:
		conn = sqlite3.connect(_db_path(store_dir), timeout=5)
		conn.execute("PRAGMA busy_timeout=5000")
		conn.execute("PRAGMA auto_vacuum=FULL")
		conn.execute("PRAGMA journal_mode=WAL")
		conn.execute("CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
		conn.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, record_json TEXT NOT NULL)")
	finally:
		os.umask(old_umask)
	_secure_store(store_dir)
	return conn


def _installation_id(conn):
	"""Return the stored installation id, creating it on first use."""
	row = conn.execute("SELECT value FROM metadata WHERE key = 'installation_id'").fetchone()
	if row:
		return row[0]
	value = str(uuid.uuid4())
	conn.execute("INSERT INTO metadata(key, value) VALUES('installation_id', ?)", (value,))
	return value


def _identity_hash(value, kind):
	"""Return the salted SHA-256 of an identity VALUE of the given KIND."""
	return "sha256:" + hashlib.sha256(("session-master-host-telemetry:" + kind + ":" + value).encode("utf-8", "replace")).hexdigest()


def _identity_env_names():
	"""Return the environment variable names that may hold a session identity."""
	seen = ["SESSION_MASTER_SESSION_ID"]
	for provider in P.PROVIDERS:
		for name in (P.PROVIDER_METADATA.get(provider) or {}).get("envs") or ():
			if re.search(r"_(?:SESSION|THREAD|CONVERSATION|TASK)_ID$", name) and name not in seen:
				seen.append(name)
	return seen


def _provider_context():
	"""Return the detected provider and its adapter."""
	provider = P.env_provider_hint()
	if provider not in P.PROVIDERS:
		return {"status": "unavailable", "value": None, "source": "providers.env_provider_hint"}
	if os.environ.get("SESSION_MASTER_PROVIDER", "").strip().lower() == provider:
		source = "env:SESSION_MASTER_PROVIDER"
	else:
		source = "providers.env_provider_hint"
		provider_envs = (P.PROVIDER_METADATA.get(provider) or {}).get("envs") or ()
		provider_envs = [name for name in provider_envs if re.search(r"_(?:SESSION|THREAD|CONVERSATION|TASK)_ID$|_SESSION_PID$", name)]
		for name in provider_envs + [name for name in _identity_env_names() if name not in provider_envs]:
			if os.environ.get(name):
				source = "env:" + name
				break
	return {"status": "observed", "value": provider, "source": source}


def _session_identity(provider, hook_id=None):
	"""Return the hashed identity of the current session, or None."""
	try:
		meta = P.env_session_ids(None, provider.get("value"))
		raw = meta.get("session_id") if isinstance(meta, dict) else None
	except Exception:
		raw = None
	if not raw and isinstance(hook_id, str) and hook_id:
		return {"status": "observed", "value": _identity_hash(hook_id, "session"), "source": "provider hook session_id"}
	if not raw:
		return {"status": "unavailable", "value": None, "source": "providers.env_session_ids"}
	source = "providers.env_session_ids"
	for name in _identity_env_names():
		if os.environ.get(name) == raw:
			source = "env:" + name
			break
	return {"status": "observed", "value": _identity_hash(str(raw), "session"), "source": source}


def _host_identity(adapter):
	"""Return the hashed host identity (adapter value or machine id)."""
	if adapter is not None and callable(getattr(adapter, "host_identity", None)):
		try:
			item = adapter.host_identity()
		except Exception:
			item = None
		if isinstance(item, dict) and item.get("id"):
			return {"status": "observed", "value": _identity_hash(str(item["id"]), "host"), "source": "provider capability adapter"}
	for name in ("SESSION_MASTER_HOST_ID", "HOST_ID"):
		value = os.environ.get(name)
		if value:
			return {"status": "observed", "value": _identity_hash(value, "host"), "source": "env:" + name}
	return {"status": "unavailable", "value": None, "source": "host identity capability"}


def _host_uptime():
	"""Return the host uptime in seconds, or None when unknown."""
	system = platform.system()
	if system == "Linux":
		try:
			with open("/proc/uptime", encoding="ascii") as f:
				return {"status": "observed", "value_seconds": float(f.read().split()[0]), "source": "os:/proc/uptime"}
		except (OSError, ValueError, IndexError):
			pass
	elif system == "Darwin":
		try:
			boot = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=2)
			match = re.search(r"\bsec\s*=\s*(\d+)", boot.stdout)
			if boot.returncode == 0 and match:
				return {"status": "observed", "value_seconds": max(0, time.time() - int(match[1])), "source": "macOS kern.boottime"}
		except (OSError, subprocess.SubprocessError):
			pass
	elif system == "Windows":
		try:
			import ctypes
			ticks = ctypes.windll.kernel32.GetTickCount64
			ticks.restype = ctypes.c_uint64
			value = ticks() / 1000.0
			return {"status": "observed", "value_seconds": float(value), "source": "Windows GetTickCount64"}
		except Exception:
			pass
	return {"status": "unavailable", "value_seconds": None, "source": "host uptime API unavailable"}


def _process_uptime(pid):
	"""Return the uptime of process PID in seconds, or None."""
	try:
		pid = int(pid)
		if pid <= 0:
			return {"status": "unavailable", "value_seconds": None, "source": "process ID unavailable"}
		if platform.system() == "Linux":
			with open("/proc/uptime", encoding="ascii") as f:
				host_up = float(f.read().split()[0])
			with open("/proc/%d/stat" % pid, encoding="ascii") as f:
				stat = f.read()
			fields = stat[stat.rfind(")") + 2:].split()
			start_ticks = int(fields[19])
			return {"status": "observed", "value_seconds": max(0.0, host_up - start_ticks / float(os.sysconf("SC_CLK_TCK"))), "source": "os:/proc/<pid>/stat"}
		if platform.system() == "Darwin":
			result = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=2)
			value = result.stdout.strip()
			if result.returncode == 0 and re.fullmatch(r"(?:\d+-)?(?:\d+:)?\d+:\d+", value):
				days, _, rest = value.rpartition("-")
				seconds = sum(int(part) * (60 ** i) for i, part in enumerate(reversed(rest.split(":"))))
				return {"status": "observed", "value_seconds": seconds + int(days or 0) * 86400, "source": "os:ps elapsed seconds"}
	except (OSError, ValueError, IndexError, subprocess.SubprocessError):
		pass
	return {"status": "unavailable", "value_seconds": None, "source": "process start time unavailable"}


def _health_sample(pid):
	"""Opt in to numeric process metrics only. Do not request command lines or environments."""
	if not pid or os.name != "posix" or os.environ.get("SESSION_MASTER_HEALTH_SAMPLES") != "1":
		return None
	try:
		if int(pid) <= 0:
			return None
		result = subprocess.run(["ps", "-p", str(int(pid)), "-o", "pcpu=,rss="], capture_output=True, text=True, timeout=2)
		if result.returncode == 0 and re.fullmatch(r"\s*\d+(?:\.\d+)?\s+\d+\s*", result.stdout):
			cpu, rss = result.stdout.split()
			return float(cpu), int(rss) * 1024
	except (OSError, ValueError, subprocess.SubprocessError):
		pass
	return None


def _availability(provider, session, host, event, master_claim_age, signal_status, session_pid=None):
	"""Build the availability summary (process, host and session ages) for one event."""
	process = _process_uptime(os.getpid())
	try:
		session_pid = session_pid or P.env_session_pid()
	except Exception:
		session_pid = None
	sample = _health_sample(session_pid) if event in ("master_claim", "last_seen", "kit_observation") else None
	return {
		"provider": provider,
		"host_id": host,
		"session_id": session,
		"host_uptime": _host_uptime(),
		"observer_process_uptime": process,
		"session_process_uptime": _process_uptime(session_pid) if session_pid else {"status": "unavailable", "value_seconds": None, "source": "provider session PID not exposed"},
		"age_since_latest_master_claim": master_claim_age,
		"cpu_snapshot": {"status": "observed" if sample else "unavailable", "value": sample[0] if sample else None, "source": "optional ps CPU percent"},
		"memory_snapshot": {"status": "observed" if sample else "unavailable", "value_bytes": sample[1] if sample else None, "source": "optional ps RSS bytes"},
		"session_start": {"status": "observed" if event == "session_start" and signal_status == "observed" else "unavailable", "source": "provider session hook"},
		"session_resume": {"status": "observed" if event == "session_resume" and signal_status == "observed" else "unavailable", "source": "provider session hook"},
		"last_seen": {"status": "observed" if event == "last_seen" and signal_status == "observed" else "unavailable", "source": "provider post-tool hook"},
		"session_exit": {"status": "observed" if event == "session_end" and signal_status == "observed" else "unavailable", "source": "provider session-end hook"},
		"session_suspend": {"status": "observed" if event == "session_suspend" and signal_status == "observed" else "unavailable", "source": "provider capability adapter" if event == "session_suspend" else "no suspend capability adapter"},
		"session_restart": {"status": "observed" if event == "session_restart" and signal_status == "observed" else "unavailable", "source": "provider capability adapter" if event == "session_restart" else "no restart capability adapter"},
		"termination_cause": {"status": "unavailable", "value": "unknown", "source": "no observed termination-cause field"},
	}


def _timestamp(now=None):
	"""Return NOW (default: current time) as a UTC ISO-8601 string."""
	if now is None:
		dt = datetime.datetime.now(datetime.timezone.utc)
	elif isinstance(now, datetime.datetime):
		dt = now if now.tzinfo else now.replace(tzinfo=datetime.timezone.utc)
	else:
		dt = datetime.datetime.fromtimestamp(float(now), datetime.timezone.utc)
	return dt.astimezone(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _adapter_lifecycle(adapter, event, payload):
	"""Return the lifecycle signal the adapter reports for EVENT, or None."""
	if adapter is None or not callable(getattr(adapter, "lifecycle_signal", None)):
		return None
	try:
		candidate = adapter.lifecycle_signal(event, payload)
	except Exception:
		return None
	if not isinstance(candidate, dict) or candidate.get("name") not in ("session_start", "session_resume", "session_end", "session_suspend", "session_restart"):
		return None
	status = candidate.get("status")
	if status not in ("observed", "unavailable"):
		return None
	return {
		"name": candidate["name"],
		"status": status,
		"source": "provider capability adapter",
		"value": {},
	}


def _hook_signal(event, payload, adapter):
	"""Derive the lifecycle signal of EVENT from the hook PAYLOAD and the adapter."""
	payload = payload if isinstance(payload, Mapping) else {}
	hook_source = payload.get("source") if event == "session_start" else None
	hook_source = hook_source if hook_source in ("startup", "resume", "clear", "compact") else "unknown"
	safe_payload = {"source": hook_source} if event == "session_start" else {}
	adapted = _adapter_lifecycle(adapter, event, safe_payload)
	if adapted:
		return adapted
	if event == "session_start":
		name = "session_resume" if hook_source == "resume" else "session_start"
		return {"name": name, "status": "observed", "source": "provider session-start hook", "value": {"hook_source": hook_source}}
	if event == "session_end":
		reason = payload.get("reason")
		cause = reason if reason in ("timeout", "exit", "shutdown", "restart") else "unknown"
		return {"name": "session_end", "status": "observed", "source": "provider session-end hook", "value": {"termination_cause": cause}}
	return None


def _append_record(store_dir, event, source, value=None, run_id=None, adapter=None, now=None, throttle_key=None, signal_status="observed", session_pid=None, hook_id=None):
	"""Store one telemetry record (throttled per THROTTLE_KEY) and return it, or None when skipped."""
	now_dt = datetime.datetime.now(datetime.timezone.utc) if now is None else (now if isinstance(now, datetime.datetime) else datetime.datetime.fromtimestamp(float(now), datetime.timezone.utc))
	if now_dt.tzinfo is None:
		now_dt = now_dt.replace(tzinfo=datetime.timezone.utc)
	stamp = _timestamp(now_dt)
	provider = _provider_context()
	session = _session_identity(provider, hook_id)
	host = _host_identity(adapter or _adapter_for(provider.get("value")))
	# Keep forks distinct without persisting their raw provider identifiers.
	thread = os.environ.get("CODEX_THREAD_ID") if provider.get("value") == "gpt" else None
	identity = {"host_id": host, "session_id": session}
	if thread:
		identity["thread_id"] = {"value": _identity_hash(thread, "thread"), "status": "observed", "source": "env:CODEX_THREAD_ID"}
	conn = _connect(store_dir)
	try:
		conn.execute("BEGIN IMMEDIATE")
		if throttle_key:
			scope = (provider.get("value"), host.get("value"), session.get("value"), identity.get("thread_id", {}).get("value"), throttle_key)
			key = "last_seen:" + _identity_hash(json.dumps(scope), "heartbeat")
			row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
			if row and 0 <= now_dt.timestamp() - float(row[0]) < LAST_SEEN_INTERVAL_SECONDS:
				conn.rollback()
				return None
			conn.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES(?, ?)", (key, str(now_dt.timestamp())))
		if event == "master_claim":
			conn.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES('master_claimed_at', ?)", (str(now_dt.timestamp()),))
			fence = (value or {}).get("fence_token") if isinstance(value, dict) else None
			if isinstance(fence, int):
				conn.execute("INSERT OR REPLACE INTO metadata(key, value) VALUES('master_claim_fence', ?)", (str(fence),))
			else:
				conn.execute("DELETE FROM metadata WHERE key = 'master_claim_fence'")
		install_id = _installation_id(conn)
		claim = conn.execute("SELECT value FROM metadata WHERE key = 'master_claimed_at'").fetchone()
		master_claim_age = {"status": "unavailable", "value_seconds": None, "source": "no observed master_claim event"}
		if claim:
			master_claim_age = {"status": "observed", "value_seconds": max(0.0, now_dt.timestamp() - float(claim[0])), "source": "session-master/master_claim timestamp"}
			fence = conn.execute("SELECT value FROM metadata WHERE key = 'master_claim_fence'").fetchone()
			if fence:
				master_claim_age["fence_token"] = int(fence[0])
		availability = _availability(provider, session, host, event, master_claim_age, signal_status, session_pid)
		cause = (value or {}).get("termination_cause")
		if event == "session_end" and cause and cause != "unknown":
			availability["termination_cause"] = {"status": "observed", "value": cause, "source": "provider session-end hook"}
		record = {
			"schema_version": SCHEMA_VERSION,
			"installation_id": install_id,
			"run_id": run_id or _RUN_ID,
			"timestamp": stamp,
			"event": event,
			"signal_source": source,
			"signal_status": signal_status if signal_status in ("observed", "unavailable", "inferred") else "unavailable",
			"signal_value": value if isinstance(value, dict) else {},
			"provider": provider,
			"identity": identity,
			"availability": availability,
		}
		conn.execute("INSERT INTO events(timestamp, record_json) VALUES(?, ?)", (stamp, json.dumps(record, separators=(",", ":"), sort_keys=True)))
		cutoff = _timestamp(now_dt - datetime.timedelta(days=RETENTION_DAYS))
		conn.execute("DELETE FROM events WHERE timestamp < ?", (cutoff,))
		conn.execute("DELETE FROM metadata WHERE key LIKE 'last_seen:%' AND CAST(value AS REAL) < ?", (now_dt.timestamp() - LAST_SEEN_INTERVAL_SECONDS,))
		conn.execute("DELETE FROM events WHERE seq NOT IN (SELECT seq FROM events ORDER BY seq DESC LIMIT ?)", (MAX_EVENTS,))
		conn.commit()
		_secure_store(store_dir)
		return record
	finally:
		conn.close()


def _records(store_dir, limit=20):
	"""Return the latest LIMIT telemetry records, newest first."""
	if not os.path.isfile(_db_path(store_dir)):
		return []
	conn = _connect(store_dir)
	try:
		rows = conn.execute("SELECT record_json FROM events ORDER BY seq DESC LIMIT ?", (max(1, min(int(limit), MAX_EVENTS)),)).fetchall()
		return [json.loads(row[0]) for row in rows]
	finally:
		conn.close()


def _scope(row):
	"""Return the scope label (session, host or unknown) of a record ROW."""
	identity = row.get("identity") or {}
	return ((row.get("provider") or {}).get("value"),) + tuple((identity.get(key) or {}).get("value") for key in ("host_id", "session_id", "thread_id"))


def audit(store_dir, limit=20):
	"""Summarize the stored telemetry (counts, latest record, gaps)."""
	all_records = _records(store_dir, MAX_EVENTS)
	recent = all_records[:max(1, min(int(limit), MAX_EVENTS))]
	latest = recent[0] if recent else None
	availability = {}
	if latest:
		availability.update(latest.get("availability") or {})
		# The timeline is project-wide. Summarize only the latest session, never merge anonymous observations.
		scope = _scope(latest)
		matching = [row for row in all_records if _scope(row) == scope] if scope[2] else [latest]
		for key in ("session_start", "session_resume", "last_seen", "session_exit", "session_suspend", "session_restart"):
			seen = next((row for row in matching if ((row.get("availability") or {}).get(key) or {}).get("status") == "observed"), None)
			if seen:
				item = dict((seen.get("availability") or {}).get(key) or {})
				item["last_observed_at"] = seen.get("timestamp")
				availability[key] = item
				if key == "session_exit":
					availability["termination_cause"] = seen["availability"]["termination_cause"]
	return {
		"schema_version": SCHEMA_VERSION,
		"retention_days": RETENTION_DAYS,
		"max_events": MAX_EVENTS,
		"latest": latest,
		"recent": recent,
		"signal_availability": availability,
	}


def audit_text(summary):
	"""Render the audit SUMMARY as text lines."""
	latest = summary.get("latest")
	if not latest:
		return "Host telemetry: no observations recorded. Use `master.py host-telemetry record` for a content-free local observation."
	availability = summary.get("signal_availability") or latest.get("availability") or {}
	provider = (latest.get("provider") or {})
	identity = latest.get("identity") or {}
	lines = ["Host/session telemetry (local, content-free)",
	         "Installation: %s" % latest.get("installation_id", "unknown"),
	         "Latest observation: %s  %s  source=%s" % (latest.get("timestamp", "unknown"), latest.get("event", "unknown"), latest.get("signal_source", "unknown")),
	         "Provider: %s (%s; %s)" % (provider.get("value") or "unknown", provider.get("status", "unavailable"), provider.get("source", "unknown")),
	         "Host ID: %s (%s)" % ((identity.get("host_id") or {}).get("value") or "unknown", (identity.get("host_id") or {}).get("status", "unavailable")),
	         "Session ID: %s (%s)" % ((identity.get("session_id") or {}).get("value") or "unknown", (identity.get("session_id") or {}).get("status", "unavailable"))]
	for key, label in (("host_uptime", "Host uptime"), ("observer_process_uptime", "Observer process uptime (diagnostic)"), ("session_process_uptime", "Provider process uptime"), ("age_since_latest_master_claim", "Age since latest master claim"), ("cpu_snapshot", "CPU snapshot"), ("memory_snapshot", "Memory snapshot"), ("session_start", "Session start"), ("session_resume", "Session resume"), ("last_seen", "Provider last seen"), ("session_exit", "Session exit"), ("session_suspend", "Session suspend"), ("session_restart", "Session restart"), ("termination_cause", "Termination cause")):
		item = availability.get(key) or {}
		value = item.get("value_seconds") if "value_seconds" in item else item.get("value_bytes", item.get("value", item.get("last_observed_at")))
		if value is None:
			value = "unknown"
		lines.append("%s: %s (%s; %s)" % (label, value, item.get("status", "unavailable"), item.get("source", "unknown")))
	lines.append("Recent observations:")
	for row in summary.get("recent") or []:
		lines.append("  %s  %s  %s" % (row.get("timestamp", "?"), row.get("event", "?"), row.get("signal_source", "?")))
	return "\n".join(lines)


def _on_master_claim(payload, store_dir):
	"""Record a master claim event."""
	value = {}
	payload = payload if isinstance(payload, Mapping) else {}
	if isinstance(payload.get("fence_token"), int):
		value["fence_token"] = payload["fence_token"]
	_append_record(store_dir, "master_claim", "session-master/master_claim", value, session_pid=payload.get("pid"))


def _on_session_event(event, payload, store_dir):
	"""Record a session lifecycle event."""
	provider = _provider_context()
	adapter = _adapter_for(provider.get("value"))
	payload = payload if isinstance(payload, Mapping) else {}
	signal = _hook_signal(event, payload, adapter)
	if signal:
		_append_record(store_dir, signal["name"], signal["source"], signal.get("value"), adapter=adapter, signal_status=signal["status"], hook_id=payload.get("session_id"))


def _on_post_tool(_tool_name, _tool_input, _data, store_dir):
	"""Record a tool-use heartbeat (throttled)."""
	hook_id = _data.get("session_id") if isinstance(_data, Mapping) else None
	_append_record(store_dir, "last_seen", "provider PostToolUse hook", throttle_key="post_tool", hook_id=hook_id)


def _command(args, store_dir):
	"""Run the `host-telemetry` command ARGS (audit or record listing)."""
	args = list(args or [])
	if args and args[0] == "record":
		record = _append_record(store_dir, "kit_observation", "session-master/explicit record command")
		print("recorded %s" % (record.get("run_id") if record else "(rate limited)"))
		return 0
	limit = 20
	if "--limit" in args:
		try:
			i = args.index("--limit")
			limit = max(1, min(int(args[i + 1]), MAX_EVENTS))
		except (ValueError, IndexError):
			print("--limit requires an integer from 1 to %d" % MAX_EVENTS)
			return 2
	summary = audit(store_dir, limit)
	if "--json" in args:
		print(json.dumps(summary, indent=2, sort_keys=True))
	else:
		print(audit_text(summary))
	return 0


def register(api):
	"""Register the telemetry hooks and the `host-telemetry` command."""
	store_dir = _store_dir(api.project_dir)
	api.command("host-telemetry", lambda args: _command(args, store_dir), help="record or inspect local host/session health observations", args="[record|--json] [--limit N]")
	api.on("master_claim", lambda payload: _on_master_claim(payload, store_dir))
	api.on("session_start", lambda payload: _on_session_event("session_start", payload, store_dir))
	api.on("session_end", lambda payload: _on_session_event("session_end", payload, store_dir))
	api.on_post_tool(lambda tool, tool_input, data: _on_post_tool(tool, tool_input, data, store_dir))
