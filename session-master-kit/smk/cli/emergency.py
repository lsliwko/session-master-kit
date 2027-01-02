"""Stop, inspect and restart an installation without a dashboard or a master session."""
import os
import sys
import time

from smk.base import suspension
from smk.base import platform_compat as PC
from smk.cli import emergency_jobs as jobs, recovery as evidence, service_control as control
from smk.jobqueue import store
from smk.session import handover, home, locking, master_lock, services
from smk.upkeep import handover_render


def _report():
	"""Keep the original evidence until the incident is closed."""
	saved = evidence.read_report()
	if saved and saved["phase"] != "resumed":
		return saved
	return dict(v=1, id=os.urandom(16).hex(), at=evidence.now(), home=str(evidence.ROOT), state=str(evidence.STATE),
	            queue=str(evidence.QUEUE), phase="draining", items=[], snapshot=[])


def _observe(report, registry):
	"""The snapshot may predate cooperative exits only when the operator ran stop."""
	items = report["items"]
	recorded = control.records()
	for name, svc in registry.items():
		state, rec = control.inspect(name, svc)
		# A cooperative exit can precede even the first Python instruction of a shell stop.
		previous = recorded.get(name, {})
		if name == "index-watch" and state == "dead" and services._watch_rec().get("generation"):
			state = "recorded"
		if state == "dead" and previous.get("pid") and not services.held(name):
			state, rec = "recorded", previous
		if state in ("alive", "unknown", "recorded"):
			items.append(evidence.item("service", name, "observed", state, rec.get("pid"), rec.get("lstart")))
	for e in evidence.inventory():
		if e.get("archived") or e.get("done"):
			continue
		if e.get("kind") == "agent":
			items.append(evidence.item("agent", e.get("agent"), "observed", str(e.get("status") or ""),
			                           e.get("worker_pid"), e.get("worker_lstart"), run=e.get("run_id")))
		else:
			items.append(evidence.item("external", "manual registration", "external", "left alone", e.get("pid"), e.get("lstart")))
			print("Registered program pid %s left alone" % e.get("pid"))
	for j in evidence.queue_rows():
		if jobs.ours(j) and (j["state"] not in store.FINAL or store.unconfirmed(j) or j.get("end_works")):
			items.append(evidence.item("job", j["id"], "observed" if j["state"] == "waiting" and not j.get("end_works") else "pending",
			                           j["state"], machine=j.get("machine"), run=j.get("run")))
	for _, pid in master_lock.repo_sessions():
		proc = PC.fresh_process_row(pid) or {}
		program = os.path.basename((proc.get("cmd") or "unknown").split()[0])
		items.append(evidence.item("session", program, "external", "close by hand", pid, proc.get("start")))
		print("Open session %s pid %s, close by hand" % (program, pid))
	for name in ("other editors", "system schedules", "cloud schedules", "paid remote runs", "unrecorded test browsers"):
		items.append(evidence.item("external", name, "external", "check separately"))


def _reconcile(report):
	"""Never infer the end of a remote run from disappearance or a local ssh exit."""
	rows = evidence.queue_rows()
	for item in report["items"]:
		if item["kind"] == "job" and item["state"] == "pending":
			row = next((j for j in rows if jobs.ours(j) and j.get("run") == item["run"] and str(j["id"]) == item["name"]), None)
			if row and not row.get("end_works") and not store.needs_exit(row) and (
			        row["state"] != "waiting" or row.get("hold") or (row.get("start") or {}).get("held")):
				item.update(state="ended", detail=store.STOPPED if row["state"] in store.ACTIVE else row["state"])
			else:
				item["detail"] = "unconfirmed job %s on %s" % (item["name"], item["machine"])


def stop():
	"""All independent drains are attempted even if another registry is unreadable."""
	report = _report()
	issues, lines = [], []
	def attempt(label, fn):
		try:
			return fn()
		except Exception as ex:
			issues.append("%s: %s" % (label, ex))
			return None
	registry = attempt("services", control.all_services) or {}
	evidence.STATE.mkdir(parents=True, exist_ok=True)
	def capture():
		with locking.master_guard(master_lock.GUARD, False, wait=60):
			previous = master_lock.read_lock()
			attempt("inventory", lambda: _observe(report, registry))
			attempt("snapshot", lambda: evidence.snapshot(report))
			if previous:
				if master_lock.lock_unreadable(previous):
					raise OSError("master record unreadable")
				master_lock._next_fence_token(previous)
				os.unlink(master_lock.LOCK)
				print("Revoked previous master pid %s" % previous.get("pid"))
	attempt("marker", evidence.repair_marker)
	attempt("half done: look here first: guard", capture)
	attempt("evidence", lambda: evidence.save(report, "draining"))
	attempt("hold queue", jobs.suspend)
	attempt("agents", lambda: jobs.stop_agents(lines))
	attempt("queue jobs", lambda: jobs.stop_jobs(lines))
	for line in lines:
		print(line)
		if "not stopped" in line or "half done" in line:
			issues.append(line)
	# Give a cooperative stop time to drain, without signalling a writer or taking its transition lock.
	until = time.monotonic() + 60
	for name in ("dashboard", "queue"):
		if name not in registry:
			continue
		while True:
			result = attempt(name, lambda: control.inspect(name, registry[name]))
			if not result or result[0] not in ("alive", "unknown"):
				break
			if time.monotonic() >= until:
				issues.append("half done: look here first: " + name)
				break
			time.sleep(0.25)
	while suspension.present(evidence.STATE / "finish.mark") and time.monotonic() < until:
		time.sleep(.25)
	recorded = attempt("service records", control.records) or {}
	for name, svc in registry.items():
		result = attempt(name, lambda: control.stop(name, svc)) if "half done: look here first: " + name not in issues else None
		if result == "already down":
			seen = next((i["pid"] for i in reversed(report["items"]) if i["kind"] == "service" and i["name"] == name and i["pid"]), None)
			if seen:
				result = "pid %s ended" % seen
			elif recorded.get(name, {}).get("pid"):
				result += " (last recorded pid %s)" % recorded[name]["pid"]
		print("service %s: %s. Restore with emergency.sh resume" % (name, result or "unconfirmed"))
	attempt("queue receipts", lambda: _reconcile(report))
	# Recheck transient operation failures against their sources on every stop.
	prefix = "half done: look here first: "
	rechecked = {prefix + name for name in ("dashboard", "queue", "pending install", str(evidence.STATE / "finish.mark"))}
	for item in report["items"]:
		if item["kind"] == "operation" and item["state"] == "half-done" and (item["detail"] in rechecked or item["detail"].startswith(prefix + "guard:")):
			item["state"] = "ended"
	deadline = time.monotonic() + 3
	while True:
		open_items = attempt("inventory", lambda: evidence.stationary(report))
		if not open_items or time.monotonic() >= deadline:
			break
		time.sleep(0.1)
	issues.extend(open_items or ())
	if not issues:
		for item in report["items"]:
			if item["kind"] == "agent" and item["pid"] and not any(line.startswith("agent " + item["name"] + " ") for line in lines):
				print("agent %s pid %s ended, review master.py brief %s --continue" % (item["name"], item["pid"], item["name"]))
	for problem in dict.fromkeys(issues):
		print("OPEN", problem)
		old = next((i for i in report["items"] if i["kind"] == "operation" and i["name"] == "stop" and i["detail"] == problem), None)
		if old is None:
			old = evidence.item("operation", "stop", "observed", problem)
			report["items"].append(old)
		if "half done" in problem:
			old["state"] = "half-done"
	evidence.save(report, "incomplete" if issues else "stopped")
	print("Report %s. Verify external schedules, editors and remote runs. Run emergency.sh %s." %
	      (evidence.REPORT, "stop again after resolving open items" if issues else "check"))
	return not issues


def _warn_next():
	"""Outside generated sections, so a handover refresh preserves the warning."""
	path = evidence.ROOT / handover.HANDOVER
	evidence.regular(path)
	line = suspension.WARNING.encode()
	if not path.exists():
		PC.state_files().write_file(str(path), line + b"\n", mode=0o600)
		return
	stamp = path.stat()
	raw = path.read_bytes()
	if line not in raw:
		nl = b"\r\n" if b"\r\n" in raw else b"\n"
		handover_render._publish(path, raw, line + nl + nl + raw, stamp)


def resume():
	"""The marker is cleared only after all launch receipts have been checked."""
	checked = suspension.ticket(evidence.MARK.lstat()) if suspension.present(evidence.MARK) else None
	report = evidence.read_report()
	if not report or report["phase"] != "stopped":
		raise OSError("run emergency.sh stop to obtain a confirmed stop first")
	evidence.regular(evidence.MARK)
	if not evidence.MARK.is_file():
		raise OSError("missing stop marker, repeat stop")
	started = []
	if suspension.present(evidence.STAGE):
		raise OSError("previous resume unfinished, repeat stop")
	# Vacate the stop name before even the read-only check. Both names block admission.
	suspension.reason(evidence.MARK)
	os.rename(evidence.MARK, evidence.STAGE)
	original = evidence.STAGE.read_bytes()
	try:
		if suspension.ticket(evidence.STAGE.lstat()) != checked:
			raise OSError("another stop won")
		with locking.master_guard(master_lock.GUARD, True, wait=60):
			if not evidence.check(report):
				evidence.latch(original)
				evidence.STAGE.unlink()
				return False
		if suspension.present(evidence.MARK):
			raise OSError("another stop won")
		jobs.suspend()
		registry = control.all_services()
		order = list(dict.fromkeys(["dashboard", "index-watch", "queue", *registry]))
		wanted = {i["name"] for i in report["items"] if i["kind"] == "service" and i["state"] == "observed"}
		os.environ[suspension.STAGE] = suspension.ticket(evidence.STAGE.stat())
		evidence.save(report, "resuming")
		for name in order:
			svc = registry.get(name)
			if not svc or name == "task-loop" or not svc.managed or not svc.enabled() or services.held(name):
				continue
			if name not in wanted:
				continue
			if svc.check()["state"] in ("foreign", "stopped"):
				continue
			suspension.require_start()
			started.append(name)
			print("service %s: %s" % (name, control.start(name, svc)))
		with locking.master_guard(master_lock.GUARD, False, wait=60):
			for name in started:
				if control.inspect(name, registry[name])[0] != "alive":
					raise OSError("service %s did not stay ready" % name)
			if not suspension.staging():
				raise OSError("another stop won")
			_warn_next()
			evidence.save(report, "resumed")
			evidence.STAGE.unlink()
			if suspension.active():
				raise OSError("another stop won")
	except BaseException:
		evidence.latch(original)
		for name in reversed(started):
			try:
				control.stop(name, registry[name])
			except Exception as ex:
				print("OPEN", name, ex)
		evidence.save(report, "incomplete")
		raise
	finally:
		os.environ.pop(suspension.STAGE, None)
	print("Services resumed. Queue held. Claim before starting the task loop or listener.")
	for i in report["items"]:
		if i["kind"] == "agent":
			print("Review before continuing: master.py brief %s --continue" % i["name"])
		elif i["kind"] == "job":
			print("Review queue job %s before release or retry." % i["name"])
	return True


def command(name, args):
	"""Terminal dispatch. Commands that only inspect never write a missing latch."""
	try:
		if name == "services":
			if len(args) != 2 or args[0] not in ("start", "stop"):
				raise ValueError("usage: services stop|start NAME")
			action, which = args
			if action == "start" and suspension.active():
				raise OSError(suspension.ERROR)
			with evidence.transition():
				registry = control.all_services()
				if which not in registry:
					raise ValueError("unknown service, choose " + ", ".join(registry))
				call = control.start if action == "start" else control.stop
				print("service %s: %s. master.py services start %s" % (which, call(which, registry[which], True), which))
			return
		if args not in (["stop"], ["check"], ["resume"]):
			raise ValueError("usage: emergency stop|check|resume")
		if args == ["stop"]:
			evidence.latch()
		with evidence.transition(read=args == ["check"]):
			if args == ["stop"]:
				# A resume already holding the lock may have transferred the first latch.
				evidence.latch()
				if suspension.present(evidence.STAGE):
					evidence.regular(evidence.STAGE)
					evidence.STAGE.unlink()
				ok = stop()
			elif args == ["check"]:
				with locking.master_guard(master_lock.GUARD, True, wait=60):
					ok = evidence.check(evidence.read_report())
			else:
				ok = resume()
			if not ok:
				sys.exit(1)
	except Exception as ex:
		sys.exit("%s: %s" % (name, ex))
