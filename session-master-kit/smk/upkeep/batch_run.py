"""`master.py batch run N` and what follows it: join the changes of a started batch on one fresh copy, run their tests once,
write the review order and the one fault list, and lock the install to exactly the files that passed.

A test result belongs to the content of the joint copy it ran on, and tests run on a throw-away copy of it.
A change that does not fit is named with file and line. A change that alone makes the joint tests fail is set aside into the next
batch. A change that still has faults after its second repair is taken out. The joint copy is the registered copy `batch-N`.
"""
import contextlib
import difflib
import hashlib
import os
from pathlib import Path
import shutil

from smk.base import flat
from smk.base.errors import KitError
from smk.copies import patches
from smk.copies.merge import conflict_report
from smk.copies.merge import merge_file
from smk.project import folders
from smk.session import home
from smk.session import processes
from smk.upkeep import batch
from smk.upkeep import findings

VERBS = ("run", "test", "review", "fault", "repair", "fixed", "drop", "passed", "install")
SKIP = (".git", ".smk", "__pycache__")
MARKERS = (b"<<<<<<< ours", b">>>>>>> theirs")


def _copies():
	"""Return the copies module."""
	return flat.submod("copies")


def source_of(key):
	"""The folder the copies of project KEY are made from."""
	return _copies().default_source(home.PROJECTS.rows[key]["folder"] if home.PROJECTS and key != "home" else None)


def files_of(change, source=None):
	"""The files the change CHANGE touches, relative to the project; a path that leaves the project is refused, with SOURCE (the
	project folder) also one that goes through a symlink there."""
	if change["patch"]:
		rels = [old or new for old, new, _mode, _hunks in patches._file_patches(Path(change["patch"]).read_bytes())]
	else:
		C = _copies()
		rels = [c["path"] for c in C.scan_changes(C.copy_info(change["job"]))]
	for rel in rels:
		patches._target_file(Path(source or Path(os.sep, "smk-no-such-folder")), rel)
	return rels


def apply(target, change):
	"""Apply CHANGE to the folder TARGET; return the list of problems (empty: applied). Nothing is written when there is one."""
	C = _copies()
	try:
		if change["patch"]:
			original, result, sources = patches._plan(Path(target), [change["patch"]])
			patches._install(Path(target), original, result, sources)
			return []
		info = C.copy_info(change["job"])
		actions, state, _ = C.plan_merge(change["job"], info, C.scan_changes(info), str(target))
		if state == "conflict":
			return [line for a in actions for line in conflict_report(a["path"], a.get("details") or [], False)]
		C.apply_actions(str(target), actions)
		return []
	except (C.MergeStop, KitError, OSError, ValueError) as ex:
		return [str(ex)]


def _put(source, target, rels):
	"""Make the files RELS of TARGET what they are in SOURCE (also: not there)."""
	try:	# all checked first
		paths = [(patches._target_file(Path(source), rel), patches._target_file(Path(target), rel)) for rel in rels]
	except patches.PatchError as ex:
		raise KitError("batch: %s" % ex) from ex
	for a, b in paths:
		if os.path.isfile(a):
			os.makedirs(os.path.dirname(b), exist_ok=True)
			shutil.copy2(a, b)
		elif os.path.isfile(b):
			os.remove(b)


def _read(path):
	"""Return the bytes of a file, or None when it cannot be read."""
	try:
		with open(path, "rb") as f:
			return f.read()
	except OSError:
		return None


class sparse:
	"""A temp folder that holds only the files RELS of SOURCE."""
	def __init__(self, source, rels):
		"""Remember the project folder and the files to put into the temporary copy."""
		self.source, self.rels = source, rels

	def __enter__(self):
		"""Make the temporary copy and return its folder."""
		self.dir = folders.temp_folder(self.source, "batch")
		_put(self.source, self.dir, self.rels)
		return self.dir

	def __exit__(self, *_):
		"""Remove the temporary copy."""
		shutil.rmtree(self.dir, ignore_errors=True)


@contextlib.contextmanager
def throwaway(source, folder):
	"""A copy of FOLDER made like an agent's copy (copies.ignore, disk budget, clone) in the temp folder of SOURCE; removed at the end."""
	C = _copies()
	tmp = folders.temp_folder(source, "batch")
	try:
		copy = os.path.join(tmp, "copy")
		os.mkdir(copy)
		clone = C._probe_clone(folder, copy)
		need, _ = C._copy_sizes(folder, [C.M.STATE, C.copies_dir(), tmp], clone)
		C._copy_tree(folder, copy, os.path.join(tmp, "base.zip"), clone, need, 0, [tmp])
		yield copy
	finally:
		shutil.rmtree(tmp, ignore_errors=True)


def measure(source, change):
	"""({file: (text before, text after)}, problems) of CHANGE alone on SOURCE."""
	try:
		rels = files_of(change, source)
	except Exception as ex:	# a copy that is gone, a broken patch: named, not a crash
		return {}, [str(ex)]
	with sparse(source, rels) as tmp:
		problems = apply(tmp, change)
		if problems:
			return {}, problems
		return {rel: (_read(os.path.join(source, rel)) or b"", _read(os.path.join(tmp, rel)) or b"") for rel in rels}, []


def changed_lines(texts):
	"""Number of added and removed lines of {file: (before, after)}."""
	total = 0
	for before, after in texts.values():
		diff = difflib.ndiff(before.decode("utf-8", "replace").splitlines(), after.decode("utf-8", "replace").splitlines()) \
			if len(before) + len(after) < 200000 else difflib.unified_diff(before.decode("utf-8", "replace").splitlines(),
			                                                              after.decode("utf-8", "replace").splitlines(), lineterm="", n=0)
		total += sum(1 for line in diff if line[:1] in "+-" and line[:3] not in ("+++", "---"))
	return total


def trial(key, number):
	"""Lines that say whether the changes of the waiting batch NUMBER fit together."""
	record = batch.read()["batches"].get(number)
	if not record or record["state"] != "waiting":
		return []
	source, rels, out = source_of(key), [], []
	fit = []
	for change in record["changes"]:
		try:
			rels += files_of(change, source)
			fit.append(change)
		except Exception as ex:
			out.append("trial merge: %s: %s" % (change["job"], ex))
	with sparse(source, rels) as tmp:
		for change in fit:
			problems = apply(tmp, change)
			out += ["trial merge: %s does not fit: %s" % (change["job"], p) for p in problems]
	return out or ["trial merge: the %d change(s) of batch %s fit together" % (len(record["changes"]), number)]


def split(changes, sizes, limit):
	"""(first, rest): changes that share a file stay together; FIRST holds groups up to LIMIT changed lines, at least one."""
	groups = []	# (files, changes)
	for change in changes:
		rels, members = set(sizes[change["job"]][1]), [change]
		for group in [g for g in groups if g[0] & rels]:
			rels |= group[0]
			members = group[1] + members
			groups.remove(group)
		groups.append((rels, members))
	groups.sort(key=lambda g: min(changes.index(c) for c in g[1]))	# the oldest change first
	first, rest, used = [], [], 0
	for _rels, members in groups:
		lines = sum(sizes[c["job"]][0] for c in members)
		if not first or not limit or used + lines <= limit:
			first += members
			used += lines
		else:
			rest += members
	return first, rest


def _batch(number, states):
	"""Return a batch record; refuse an unknown number or another state."""
	record = batch.read()["batches"].get(number)
	if record is None:
		raise KitError("batch: no batch %s" % number)
	if record["state"] not in states:
		raise KitError("batch %s is %s; this needs: %s" % (number, record["state"], ", ".join(states)))
	return record


def _change(number, fn):
	"""The one way a batch record is written: FN changes the fresh record under the lock of the batch list."""
	return batch._update(lambda data: fn(data["batches"][number]))


@contextlib.contextmanager
def _busy(number):
	"""Refuse a second command on a batch while one runs."""
	def take(record):
		"""Claim the batch for this process; refuse while another batch command runs."""
		other = record.get("busy")
		if other and processes.owner_state(other) != "dead":
			raise KitError("batch %s: another batch command is running (pid %s)" % (number, other["pid"]))
		record["busy"] = {"pid": os.getpid(), "lstart": processes.proc_start_time(os.getpid())}
	_change(number, take)
	try:
		yield
	finally:
		_change(number, lambda record: record.pop("busy", None))


def _open(record):
	"""Return the open faults of a batch."""
	return [f for f in record.get("faults", []) if f["open"]]


def _known(faults, job, place, text):
	"""True when this fault is open already."""
	return any(f["open"] and (f["job"], f["place"]) == (job, place) and f["text"] == text for f in faults)


def _fault(record, job, place, text, source, finding=None):
	"""Add a fault; `again` says that the same place of the same change failed before."""
	faults = record.setdefault("faults", [])
	if _known(faults, job, place, text):
		return
	again = any((f["job"], f["place"]) == (job, place) and f.get("round", 0) < record.get("round", 0) for f in faults)
	faults.append({"id": len(faults) + 1, "job": job, "place": place, "text": text, "source": source, "open": True,
	               "again": again, "round": record.get("round", 0)})
	if finding:
		faults[-1]["finding"] = finding


def _set_aside(key, change, why):
	"""Move CHANGE into the waiting batch of the project, with the reason."""
	def put(data):
		"""Put a change back into the waiting batch unless the job has a newer one there."""
		number, waiting = batch._waiting(data, key)
		if waiting is None:
			number = str(data["next"])
			data["next"] += 1
			waiting = data["batches"][number] = {"project": key, "state": "waiting", "changes": []}
		if change["job"] not in [c["job"] for c in waiting["changes"]]:	# added again meanwhile: the newer one stays
			waiting["changes"].append(dict(change, added=batch.time.time(), urgent=False, note=why, repairs=0))
		return number
	return batch._update(put)


def _folder(job):
	"""Return the folder of the job's copy."""
	return _copies().copy_info(job)["path"]


def _commands(record, source):
	"""The distinct test commands of the changes, each once, in their order."""
	default = _copies()._cfg(source).get("test")
	specs = [c.get("test") or default for c in record["changes"] if c.get("applied")]
	return list(dict.fromkeys(s if isinstance(s, str) else " ".join(s) for s in specs if s))


def _test(source, folder, command, job):
	"""Run one test command on a throwaway copy -> (passed, log note)."""
	with throwaway(source, folder) as copy:
		ok, log, tail = _copies().run_tests(copy, _copies().test_argv(command), job)
	return ok, "log %s\n%s" % (log, "\n".join(tail) if isinstance(tail, list) else tail)


def _culprit(source, joint, record, command):
	"""The one applied change without which COMMAND passes, else None."""
	applied = [c for c in record["changes"] if c.get("applied")]
	if len(applied) < 2:
		return None
	found = []
	for left_out in applied:
		with throwaway(source, source) as tmp:
			if any([apply(tmp, c) for c in applied if c is not left_out]):
				continue
			if _copies().run_tests(tmp, _copies().test_argv(command), "batch-alone")[0]:
				found.append(left_out)
	return found[0] if len(found) == 1 else None


def _sha(job):
	"""The content of a copy: its base and what changed since."""
	C = _copies()
	info = C.copy_info(job)
	return "%s:%s" % (info["base"], C.changes_sha(C.scan_changes(info)))


def _join(source, joint, record, rels):
	"""Put every change on the files of the project again; return the record of the faults of those that do not fit."""
	_put(source, joint, rels)
	found = {"faults": []}
	for change in record["changes"]:
		problems = apply(joint, change)
		change["applied"] = not problems
		for problem in problems:
			_fault(found, change["job"], "merge", problem, "merge")
			print("does not fit: %s: %s" % (change["job"], problem))
	return found


def _settle(number):
	"""Open conflict markers in a changed file are a fault; the state follows the open faults."""
	record = batch.read()["batches"][number]
	source, job, C = source_of(record["project"]), "batch-" + number, _copies()
	joint = _folder(job)

	def marks(folder, rel):
		"""Count the lines of a file that open with a conflict marker."""
		data = _read(os.path.join(folder, rel)) or b""
		return sum(line.startswith(MARKERS) for line in data.splitlines())
	marked = [c["path"] for c in C.scan_changes(C.copy_info(job)) if marks(joint, c["path"]) > marks(source, c["path"])]

	def put(record):
		"""Keep the conflict marker faults in step with the files that hold markers."""
		for f in record.get("faults", []):
			if f["source"] == "markers":
				f["open"] = f["place"] in marked
		for rel in marked:
			if not any(f["open"] and f["place"] == rel and f["source"] == "markers" for f in record.get("faults", [])):
				_fault(record, "?", rel, "open conflict markers", "markers")
		record["state"] = "repair" if _open(record) else "joined"
	_change(number, put)


def run(number, again=False):
	"""Handle `batch run`: join the changes of a batch in one copy."""
	states = ("started", "joined", "repair", "passed")
	record = _batch(number, states)
	key = record["project"]
	source, job = source_of(key), "batch-" + number
	C = _copies()
	if record["state"] != "started":
		if not again:
			raise KitError("batch %s is already joined; `batch run %s --again` joins it again on the present project" % (number, number))
		said = []
		if C.refresh_copy(job, source, write_markers=True, out=lambda line: (said.append(line), print(line))) != 0 \
		   and not any("conflict markers written" in line for line in said):	# those stay open faults (_settle)
			raise KitError("batch run: the joint copy could not take over the present project")
		for change in record["changes"]:
			if not change["applied"] and not apply(_folder(job), change):
				def put(record, name=change["job"]):
					"""Mark one change as applied and close its merge faults."""
					for c in record["changes"]:
						if c["job"] == name:
							c["applied"] = True
					for f in record["faults"]:
						if f["job"] == name and f["source"] == "merge":
							f["open"] = False
				_change(number, put)
		return test(number)
	sizes = {}
	for change in record["changes"]:
		texts, _ = measure(source, change)
		sizes[change["job"]] = (changed_lines(texts), list(texts))
	first, rest = split(record["changes"], sizes, batch.setting("max_lines", key))
	if rest:
		def move(data):
			"""Move the changes over the size limit into a batch of their own."""
			other = str(data["next"])
			data["next"] += 1
			data["batches"][other] = {"project": key, "state": "started", "started": record["started"],
			                          "start_why": "size limit, split from batch " + number, "changes": rest}
			data["batches"][number]["changes"] = first
			return other
		print("size limit: %s go into batch %s" % (", ".join(c["job"] for c in rest), batch._update(move)))
		record["changes"] = first
	if C.make_copy(job, source) != 0:
		raise KitError("batch run: no joint copy")
	joint = _folder(job)
	rels = [r for c in first for r in sizes[c["job"]][1]]
	found = _join(source, joint, record, rels)
	while True:
		results, sha = {}, _sha(job)
		for command in _commands(record, source):
			ok, tail = _test(source, joint, command, job)
			results[command] = [ok, sha]
			print("test %s: %s" % ("passed" if ok else "FAILED", command))
			if ok:
				continue
			bad = _culprit(source, joint, record, command)
			if bad is None:
				_fault(found, "?", command, tail, "test")
				continue
			other = _set_aside(key, bad, "joint test failed: " + command)
			print("set aside: %s makes `%s` fail; it is in batch %s now" % (bad["job"], command, other))
			record["changes"] = [c for c in record["changes"] if c is not bad]
			found = _join(source, joint, record, rels)	# the others once more, without it
			break
		else:
			break
	if not results:
		print("no test command: set copies.test or give --test with `batch add`")
	_change(number, lambda r: r.update(changes=record["changes"], faults=found["faults"], tests=results, round=0, reviewed=False, counts={}))
	_settle(number)
	print("batch %s joined in %s: %d fault(s)" % (number, joint, len(_open(batch.read()["batches"][number]))))


def test(number, every=False):
	"""Handle `batch test`: run the batch's test commands on the joint copy."""
	record = _batch(number, ("joined", "repair", "passed"))
	source, job = source_of(record["project"]), "batch-" + number
	joint, sha = _folder(job), _sha(job)
	for command in _commands(record, source):
		if not every and record.get("tests", {}).get(command) == [True, sha]:
			continue
		ok, tail = _test(source, joint, command, job)
		print("test %s: %s" % ("passed" if ok else "FAILED", command))

		def put(r):
			"""Record one test result and open or close its fault."""
			r.setdefault("tests", {})[command] = [ok, sha]
			for f in r.get("faults", []):
				if f["source"] == "test" and f["place"] == command:
					f["open"] = False
			if not ok:
				_fault(r, "?", command, tail, "test")
		_change(number, put)
	_settle(number)


def _write(number, name, lines):
	"""Write a text file into the batch's state folder and return its path."""
	folder = os.path.join(home.STATE, "batch-%s" % number)
	os.makedirs(folder, exist_ok=True)
	path = os.path.join(folder, name)
	Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
	return path


def fault(number, found):
	"""Handle `batch fault`: record the review findings FOUND [(change, kind, place, text)] as findings and as faults to repair."""
	record = _batch(number, ("joined", "repair", "passed"))
	changes = {c["job"]: c["tasks"] for c in record["changes"]}
	for job, _, _, _ in found:
		if job != "?" and job not in changes:
			raise KitError("batch fault: %s is not a change of batch %s" % (job, number))

	def put(r):
		"""Record the new faults as findings and add them, both while no other command can write the batch list."""
		new = []
		for job, kind, place, text in found:
			if not _known(r.get("faults", []), job, place, text) and not any((job, place, text) == (n["change"], n["place"], n["claim"]) for n in new):
				new.append({"tasks": changes.get(job, []), "change": job, "place": place, "claim": text, "kind": kind})
		if not new:
			return []
		# reuse: a run that stopped after this write and before the batch list was saved left its findings behind
		ids = findings.add("batch-" + number, new, "batch-" + number, reuse=True)
		for row, ident in zip(new, ids):
			_fault(r, row["change"], row["place"], row["claim"], "review", ident)
		r["state"] = "repair"
		return ids
	ids = _change(number, put)
	if ids:
		print("recorded finding(s) %s" % ",".join(map(str, ids)))


def _take_out(number, record, change, joint, source):
	"""Remove CHANGE from the joint copy and keep the repairs of the others: a three-way merge per file."""
	rels = files_of(change)
	rest = [c for c in record["changes"] if c.get("applied") and c is not change]
	every = [r for c in rest for r in files_of(c)] + rels
	with sparse(source, every) as base, sparse(source, every) as without:
		for c in [c for c in record["changes"] if c.get("applied")]:
			apply(base, c)
		for c in rest:
			apply(without, c)
		for rel in rels:
			b, o, t = (_read(os.path.join(d, rel)) for d in (base, joint, without))
			if o == b or t is None:
				_put(without, joint, [rel])
			elif b is not None and o is not None and b != t:
				merged, conflicts, _ = merge_file(patches._lines(b), patches._lines(o), patches._lines(t))
				Path(joint, rel).write_bytes(b"".join(merged))
				if conflicts:
					print("conflict in %s after taking out %s: resolve the markers" % (rel, change["job"]))


def repair(number):
	"""Handle `batch repair`: set aside changes repaired twice without success and print the brief for the rest."""
	record = _batch(number, ("repair",))
	key = record["project"]
	source, joint = source_of(key), _folder("batch-" + number)
	out = [c for c in record["changes"] if c.get("repairs", 0) >= 2 and any(f["job"] == c["job"] for f in _open(record))]
	for change in out:
		if change.get("applied"):
			_take_out(number, record, change, joint, source)
		other = _set_aside(key, change, "still faulty after the second repair")
		print("taken out: %s still fails after two repairs; it is in batch %s now" % (change["job"], other))
		record["changes"].remove(change)
	gone = [c["job"] for c in out]

	def take(r):
		"""Remove the set aside changes and their faults from the batch."""
		r["changes"] = [c for c in r["changes"] if c["job"] not in gone]
		r["faults"] = [f for f in r.get("faults", []) if f["job"] not in gone]
	_change(number, take)
	_settle(number)
	if not _open(batch.read()["batches"][number]):
		print("batch %s: no fault left; run `batch test %s`" % (number, number))
		return

	def count(r):
		"""Count one repair round for each change with an open fault."""
		for change in r["changes"]:
			if any(f["job"] == change["job"] for f in _open(r)):
				change["repairs"] = change.get("repairs", 0) + 1
		r["round"] = r.get("round", 0) + 1
		return _open(r)
	faults = _change(number, count)
	lines = ["# Faults of batch %s" % number, "", "Work on the joint copy only: %s. Repair every fault below, change nothing else." % joint,
	         "A change that did not fit is not in the copy: put it in by hand. Then `master.py batch fixed %s FAULT...` for each repaired one." % number,
	         "A test fault without a change (?) has to be traced first."]
	for f in faults:
		lines += ["", "## Fault %d: %s, %s (%s)" % (f["id"], f["job"], f["place"], f["source"])]
		if f.get("again"):
			lines.append("Second failure of this place: simplify it or take it out, do not patch it again.")
		lines.append(f["text"])
	print("one repair agent gets: " + _write(number, "faults.md", lines))


def fixed(number, ids):
	"""Handle `batch fixed`: close the named faults."""
	record = _batch(number, ("repair",))
	known = {str(f["id"]): f for f in record.get("faults", [])}
	if not ids or any(i not in known for i in ids):
		raise KitError("batch fixed: faults of batch %s: %s" % (number, ", ".join(known) or "none"))
	dropped = [i for i in ids if known[i].get("dropped")]
	if dropped:	# its finding stays rejected
		raise KitError("batch fixed: %s was dropped, not repaired; leave it out" % ", ".join(dropped))
	accepted = [known[i]["finding"] for i in ids if "finding" in known[i]]
	if accepted:	# first: a ledger that refuses must leave the faults open
		findings.verdict(accepted, "accepted", "repaired in batch " + number, findings._master_name())

	def put(record):
		"""Close the named faults of the record."""
		known = {str(f["id"]): f for f in record.get("faults", [])}
		for i in ids:
			known[i]["open"] = False
			for change in record["changes"]:
				if change["job"] == known[i]["job"] and known[i]["source"] == "merge":
					change["applied"] = True
	_change(number, put)
	_settle(number)


def drop(number, ident, reason):
	"""Handle `batch drop`: close a review fault that the check did not confirm; its finding is rejected for REASON."""
	record = _batch(number, ("repair",))
	found = next((f for f in record.get("faults", []) if str(f["id"]) == ident and f["source"] == "review" and f["open"]), None)
	if found is None:
		raise KitError("batch drop: %s is not an open review fault of batch %s" % (ident, number))
	if "finding" in found:
		findings.verdict([found["finding"]], "rejected", reason, findings._master_name())

	def put(r):
		"""Close the fault."""
		for f in r["faults"]:
			if str(f["id"]) == ident:
				f.update(open=False, dropped=True)
	_change(number, put)
	_settle(number)


def passed(number, full=None):
	"""Handle `batch passed`: mark the batch as ready to install when nothing is open."""
	from smk.upkeep import batch_review
	_batch(number, ("joined", "repair"))
	_settle(number)
	record = _batch(number, ("joined", "repair"))
	source, job = source_of(record["project"]), "batch-" + number
	sha = _sha(job)
	if _open(record):
		raise KitError("batch passed: batch %s is in repair, faults are open (`batch`)" % number)
	failed = [c for c in _commands(record, source) if record.get("tests", {}).get(c) != [True, sha]]
	if failed:
		raise KitError("batch passed: tests not passed on the present files: %s (run `batch test %s`)" % (", ".join(failed), number))
	if batch.setting("review", record["project"]):
		missing = batch_review.unreviewed(record)
		if missing or not record.get("reviewed") and "counts" not in record:
			raise KitError("batch passed: no review recorded%s (`batch review %s`, then `batch review %s --done JOB=PLANTED/CAUGHT ...`)"
			               % (" for " + ", ".join(missing) if missing else "", number, number))
	if full:
		ok, tail = _test(source, _folder(job), full, job)
		if not ok:
			def put(r):
				"""Record the failed full test run and send the batch to repair."""
				_fault(r, "?", full, tail, "test")
				r["state"] = "repair"
			_change(number, put)
			raise KitError("batch passed: the full run failed: " + tail)

	def done(r):
		"""Mark the batch passed unless a fault or a change came in meanwhile."""
		if _open(r) or _sha(job) != sha:
			raise KitError("batch passed: a fault or a change came in meanwhile")
		r.update(state="passed", passed_sha=sha)
	_change(number, done)
	print("batch %s passed; only these files can be installed: `batch install %s`" % (number, number))


def install(number):
	"""Handle `batch install`: put the passed batch into the project."""
	record = _batch(number, ("passed",))
	C = _copies()
	job, source = "batch-" + number, source_of(record["project"])
	info = C.copy_info(job)
	changes = C.scan_changes(info)
	if _sha(job) != record["passed_sha"]:
		raise KitError("batch install: files of the joint copy changed after the pass; the batch counts as untested (`batch test %s`)" % number)
	again = "`batch run %s --again` joins it again on the present project" % number
	for c in changes:
		now = _read(os.path.join(source, c["path"]))
		base = info["manifest"]["files"].get(c["path"])
		# the base, or already what is to be installed (an install that stopped half-way)
		if (hashlib.sha256(now).hexdigest() if now is not None else None) not in (base[0] if base else None, c["sha"]):
			raise KitError("batch install: %s changed in the project since the batch was joined; %s" % (c["path"], again))
	try:
		C.apply_actions(source, C.plan_merge(job, info, changes, source)[0])
	except (C.MergeStop, OSError) as ex:
		raise KitError("batch install: %s; %s" % (ex, again)) from ex
	_change(number, lambda r: r.update(state="installed"))


def cli(verb, args):
	"""Dispatch the batch subcommands that work on one numbered batch."""
	from smk.upkeep import batch_review
	if not args or not args[0].isdigit():
		raise KitError(batch.USAGE)
	number, rest = args[0], args[1:]
	if verb == "review" and not rest:
		return batch_review.review(number, _batch(number, ("joined", "repair")))
	if verb == "review" and rest[0] == "--done":
		return batch_review.done(number, _batch(number, ("joined", "repair")), rest[1:])
	if verb == "fault" and len(rest) == 2 and rest[0] == "--file":
		return fault(number, findings.parse(rest[1]))
	if verb == "fault" and len(rest) >= 3:
		return fault(number, [(rest[0], "fault", rest[1], " ".join(rest[2:]))])
	if verb == "drop" and len(rest) >= 2:
		with _busy_known(number):
			return drop(number, rest[0], " ".join(rest[1:]))
	actions = {("run", 0): lambda: run(number), ("repair", 0): lambda: repair(number), ("install", 0): lambda: install(number),
	           ("test", 0): lambda: test(number), ("passed", 0): lambda: passed(number)}
	if verb == "run" and rest == ["--again"]:
		action = lambda: run(number, True)
	elif verb == "test" and rest == ["--all"]:
		action = lambda: test(number, True)
	elif verb == "passed" and len(rest) == 2 and rest[0] == "--full":
		action = lambda: passed(number, rest[1])
	elif verb == "fixed":
		action = lambda: fixed(number, rest)
	else:
		action = actions.get((verb, len(rest)))
	if action is None:
		raise KitError(batch.USAGE)
	with _busy_known(number):
		return action()


@contextlib.contextmanager
def _busy_known(number):
	"""_busy() of a batch that exists."""
	_batch(number, ("waiting", "started", "joined", "repair", "passed", "installed"))
	with _busy(number):
		yield
