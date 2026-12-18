"""Local worker records, per-device gates and the read-only dashboard projection."""
from pathlib import Path
import re
import time

from smk.base import platform_compat as PC
from smk.workers.runner import LEASE, TERMINAL


def devices(master):
	"""Device discovery and manual tags alone grant no permission to run commands."""
	config = master.CONFIG.get("devices")
	if not isinstance(config, dict):
		return {}
	return {key: spec for key, spec in config.items() if isinstance(spec, dict) and spec.get("allowed") is True}


def owner_alive(master, entry):
	"""Single agent resolver adapter. A provider PID is distinct from the test PID."""
	if not entry or entry.get("done") or entry.get("archived") or entry.get("ended") or entry.get("worker_exit"):
		return False
	return master.agent_state(entry) in ("RUNNING", "WAITING", "FINISHING", "UNKNOWN", "REGISTERED")


def owners(master):
	"""Index by run too, so a fresh agent using the same job never adopts its predecessor's tests."""
	return {(e["agent"], e.get("run_id")): e for e in master.read_procs() if e.get("kind") == "agent"}


class Records:
	"""Serialize reservations, manual requests and device holds under one short local lock."""

	def __init__(self, master):
		"""Locate the worker records and device holds for this project."""
		self.root = Path(master.STATE) / "workers"
		self.sf = PC.state_files()
		self.gates = str(self.root / "devices.json")

	def guard(self):
		"""Lock reservations and holds together."""
		return self.sf.locked(self.gates)

	def path(self, wid):
		"""Validate the worker ID before building its record path."""
		if not re.fullmatch("[0-9a-f]{16}", wid):
			raise ValueError("invalid worker ID")
		return str(self.root / (wid + ".worker.json"))

	def read(self, wid):
		"""Load one worker record or report its absence."""
		row = self.sf.read_json(self.path(wid), kind=dict)
		if not row:
			raise ValueError("unavailable worker " + wid)
		return row

	def rows(self):
		"""Read the worker records in ID order."""
		return [self.read(p.name.split(".")[0]) for p in sorted(self.root.glob("*.worker.json"))]

	def save(self, row):
		"""Atomically replace one worker record."""
		self.sf.write_json(self.path(row["id"]), row)

	def changed(self, row):
		"""An in-flight reply to an earlier request cannot confirm this change."""
		row.update(revision=row.get("revision", 0) + 1, note="")
		self.save(row)

	def holds(self):
		"""Return active holds and reject unreadable device state."""
		status, data, why = self.sf.load_json(self.gates, dict)
		if status == "missing":
			return {}
		if status != "ok":
			raise OSError("worker device holds unavailable: " + why)
		return {k: v for k, v in data.items() if not v["until"] or v["until"] > time.time()}

	def reserve(self, row, limit):
		"""Paused commands keep their reservation so device continuation can restart the whole set."""
		with self.guard():
			if row["device"] in self.holds():
				raise ValueError("device paused")
			if sum(r["device"] == row["device"] and r["state"] not in TERMINAL for r in self.rows()) >= limit:
				raise ValueError("device at capacity")
			self.save(row)

	def control(self, wid, want):
		"""Validate and record a manual request under the device lock."""
		with self.guard():
			row = self.read(wid)
			if row["state"] in TERMINAL or row["want"] == "stop":
				raise ValueError("worker already ended or stopping")
			if want == "run" and row["device"] in self.holds():
				raise ValueError("device paused")
			if want == "freeze" and row["state"] == "paused":
				raise ValueError("checkpointed worker has no live process")
			if want == "pause" and row["state"] == "frozen":
				want = "freeze"
			row["want"] = want
			self.changed(row)
			return row

	def device(self, name, hold):
		"""A device hold overlays each manual intent. Removing it preserves individual pauses."""
		with self.guard():
			gates = self.holds()
			if hold:
				gates[name] = hold
			else:
				gates.pop(name, None)
			self.sf.write_json(self.gates, gates)
			rows = [r for r in self.rows() if r["device"] == name and r["state"] not in TERMINAL]
			for row in rows:
				self.changed(row)
			return rows


def sweep(master):
	"""Request shutdown through the controller. Never signal a numeric PID from a record."""
	store = Records(master)
	active = [r for r in store.rows() if r["state"] not in TERMINAL]
	if not active:
		return
	entries = owners(master)
	for r in active:
		dead = (master.owner_state(dict(pid=r["controller_pid"], lstart=r["controller_start"])) == "dead"
		        if r.get("controller_pid") else True)
		orphan = not owner_alive(master, entries.get((r["job"], r["run_id"])))
		if dead or orphan:
			with store.guard():
				row = store.read(r["id"])
				if row["state"] in TERMINAL:
					continue
				if dead and row.get("controller_pid") == r.get("controller_pid") and time.time() - row["heartbeat"] > LEASE * 2:
					row.pop("request", None)
					row.update(state="failed", note="controller lost, target lease expired")
				elif orphan:
					row.update(want="stop", reason="agent ended")
				else:
					continue
				store.save(row)


def active_jobs(master):
	"""Keep the owning work folder while a stop is pending."""
	return {r["job"] for r in Records(master).rows() if r["state"] not in TERMINAL}


def dashboard(master):
	"""One local read. Never expose command arguments, paths, endpoints or output to the panel."""
	store = Records(master)
	config = devices(master)
	grouped, capacity = {}, []
	try:
		holds, rows = store.holds(), store.rows()
	except (OSError, ValueError, KeyError):
		return {}, []
	for name, spec in config.items():
		capacity.append(dict(device=name, label=spec.get("label") or name, max_workers=spec.get("max_workers", 1),
		                     used=sum(r["device"] == name and r["state"] not in TERMINAL for r in rows),
		                     paused=name in holds, until=holds.get(name, {}).get("until")))
	for r in rows:
		item = {k: r[k] for k in ("id", "label", "task", "state", "heartbeat")}
		item["device"] = config.get(r["device"], {}).get("label") or r["device"]
		if r["state"] not in TERMINAL and r["want"] != "stop" and r["device"] not in holds:
			item["action"] = "pause" if r["want"] == "run" else "continue"
		grouped.setdefault((r["job"], r["run_id"]), []).append(item)
	return grouped, capacity
