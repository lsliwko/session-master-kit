"""`master.py batch review N`: one review order per group of at most `batch.review_group` changes, and the record of the faults
planted and caught in every change (`--done`)."""
import difflib
import json
from pathlib import Path
import re

from smk.base.errors import KitError
from smk.session import home
from smk.agents import review_run
from smk.agents import reviewers
from smk.upkeep import batch
from smk.upkeep import batch_run

STRICT = "templates/review-strict.md"
# a file or a test that the reason of a dismissed miss names; a name of one letter only with an ending that no abbreviation like "e.g." has
_EVIDENCE = re.compile(r"\w{2,}\.[A-Za-z]{1,5}\b|(?<![\w.])\w\.(?:[A-Za-z]{2,5}|[CHLRYchlry])\b|\btest[_-]\w+")


def groups(record, size):
	"""The changes of the joint copy in groups of at most SIZE, in their order; after `batch review N --split` the recorded groups."""
	applied = [c for c in record["changes"] if c.get("applied")]
	split, known = record.get("split"), {c["job"]: c for c in applied}
	if split and sorted(job for part in split for job in part) == sorted(known) and all(len(part) <= size for part in split):
		return [[known[job] for job in part] for part in split]
	return [applied[i:i + size] for i in range(0, len(applied), size)]


def _size(part, source, joint):
	"""-> (bytes of the diff, number of files) of the changes PART between the folder SOURCE and the joint copy JOINT."""
	rels = sorted({rel for change in part for rel in batch_run.files_of(change)})
	total = 0
	for rel in rels:
		old, new = ((folder / rel).read_bytes() if (folder / rel).is_file() else b"" for folder in (Path(source), Path(joint)))
		if b"\0" not in old and b"\0" not in new:
			lines = (data.decode("utf-8", "replace").splitlines(True) for data in (old, new))
			total += sum(len(line.encode("utf-8")) for line in difflib.unified_diff(*lines, rel, rel))
	return total, len(rels)


def _pack(changes, count, fits):
	"""The CHANGES in their order in groups of at most COUNT that FITS accepts; a change that fits no group stands alone."""
	parts = []
	for change in changes:
		if parts and len(parts[-1]) < count and fits(parts[-1] + [change]):
			parts[-1].append(change)
		else:
			parts.append([change])
	return parts


def _bounded(number, record, parts, source, joint):
	"""Refuse a joint review above `batch.review_max_kb` or `batch.review_max_files`; a single change above them only warns."""
	key = record["project"]
	kb, files, count = (batch.setting(name, key) for name in ("review_max_kb", "review_max_files", "review_group"))

	def over(part):
		"""-> the size of PART as text when it is above a limit, else None."""
		size, number_of = _size(part, source, joint)
		if size <= kb * 1024 and number_of <= files and len(part) <= count:
			return None
		return "%d changes, %d KB of diff, %d files" % (len(part), -(-size // 1024), number_of)

	for part in parts:
		found = over(part)
		if found and len(part) == 1:
			print("warning: %s alone is above the limit of one review (%s; limit %d KB, %d files, %d changes)" % (part[0]["job"], found, kb, files, count))
		elif found:
			split = _pack([c for p in parts for c in p], count, lambda p: not over(p))
			raise KitError("batch review: the joint review of %s is too large (%s; limit %d KB, %d files, %d changes). Split it into %s: "
			               "`master.py batch review %s --split`" % (" ".join(c["job"] for c in part), found, kb, files, count,
			                                                       " | ".join(" ".join(c["job"] for c in p) for p in split), number))


def split(number, record):
	"""Record the groups that keep every joint review inside the limits and write their review orders."""
	key = record["project"]
	if not batch.setting("review", key):
		return review(number, record)	# says that there is no review and records nothing
	source, joint = batch_run.source_of(key), batch_run._folder("batch-" + number)
	kb, files, count = (batch.setting(name, key) for name in ("review_max_kb", "review_max_files", "review_group"))
	def fits(part):
		"""True when PART stays inside both limits."""
		size, number_of = _size(part, source, joint)
		return size <= kb * 1024 and number_of <= files

	parts = _pack([c for c in record["changes"] if c.get("applied")], count, fits)
	names = [[c["job"] for c in part] for part in parts]
	batch_run._change(number, lambda r: r.update(split=names))
	review(number, dict(record, split=names))


def _sizes(part, source, joint):
	"""-> {change: [bytes of its diff, its files and tasks]}, read back when an overrun review is split."""
	return {c["job"]: [_size([c], source, joint)[0], sorted(batch_run.files_of(c)) + ["T%d" % t for t in c.get("tasks", ())]] for c in part}


def unreviewed(record):
	"""The changes in the joint copy without a recorded review."""
	counts = record.get("counts")
	if counts is None:	# recorded by an earlier kit: the whole review or nothing
		return []
	return [c["job"] for c in record["changes"] if c.get("applied") and c["job"] not in counts and c["job"] not in record.get("no_planted", ())]


def blockers(number, record):
	"""Why the recorded review of batch NUMBER allows no pass, one line each. Each planted fault must be caught or accepted
	with a reason; counts an earlier kit recorded without the accepted misses stand. A review recorded as not counting never passes."""
	found = []
	for job, accepted in (record.get("accepted") or {}).items():
		if not any(c["job"] == job and c.get("applied") for c in record["changes"]):
			continue
		planted, caught = record["counts"][job]
		missed = planted - caught - len(accepted)
		if not planted:
			found.append("no fault planted in %s" % job)
		elif missed > 0:
			found.append("%s: %d planted fault%s not caught and not accepted" % (job, missed, "s" * (missed > 1)))
	why = review_run.refusal(number, [c["job"] for c in record["changes"] if c.get("applied")])
	return found + [why] if why else found


def _arguments(args):
	"""-> ({change: [planted, caught]}, {change: [accepted misses]}) of the arguments after `--done`."""
	given, accepted, rest = {}, {}, iter(args)
	for text in rest:
		if text == "--accept":
			found = re.fullmatch(r"([^=]+)=([^|]*[^|\s][^|]*)\|(.*\S.*)", next(rest, ""), re.S)
			if not found:
				raise KitError('batch review: `--accept` needs "JOB=the missed fault | why it is accepted"')
			if any(line.split(" | ")[0] == found[2].strip() for line in accepted.get(found[1], ())):
				raise KitError("batch review: the same miss of %s is accepted twice: %s" % (found[1], found[2].strip()))
			if not _EVIDENCE.search(found[3]):
				raise KitError("batch review: the accepted miss of %s needs evidence: name in the reason the file or test that shows "
				               "it cannot matter (`... | covered by tests/test-x.py`)" % found[1])
			accepted.setdefault(found[1], []).append("%s | %s" % (found[2].strip(), found[3].strip()))
			continue
		if "=" not in text and not text.startswith("--"):
			if text in given:
				raise KitError("batch review: %s is counted twice" % text)
			given[text] = None
			continue
		found = re.fullmatch(r"(.+)=(\d+)/(\d+)", text)
		if not found or int(found[3]) > int(found[2]):
			raise KitError("batch review: `%s` is not JOB=PLANTED/CAUGHT with CAUGHT up to PLANTED" % text)
		if not int(found[2]):
			raise KitError("batch review: `%s`: no fault planted. Give just %s without counts." % (text, found[1]))
		if found[1] in given:
			raise KitError("batch review: %s is counted twice; name it once, with its final counts" % found[1])
		given[found[1]] = [int(found[2]), int(found[3])]
	for job, misses in accepted.items():
		if not given.get(job):
			raise KitError("batch review: `--accept` for %s needs its %s=PLANTED/CAUGHT in the same command" % (job, job))
		if len(misses) > given[job][0] - given[job][1]:
			raise KitError("batch review: more misses accepted for %s than its counts have" % job)
	return given, accepted


def review(number, record):
	"""Write one review order per group and print their paths."""
	key = record["project"]
	if not batch.setting("review", key):
		print("batch %s: no review for this project (setting batch.review is off)" % number)
		return
	source, joint = batch_run.source_of(key), batch_run._folder("batch-" + number)
	strict = (Path(home.KIT_DIR) / STRICT).read_text(encoding="utf-8").strip()
	parts = groups(record, batch.setting("review_group", key))
	_bounded(number, record, parts, source, joint)
	allowed = reviewers.reviewers()
	if allowed is not None:
		print("# review only on the providers ticked %s: %s" % (reviewers.SETTING, ", ".join(allowed) or "none is enabled; the reviews wait"))
	for index, part in enumerate(parts, 1):
		which = " (group %d of %d)" % (index, len(parts)) if len(parts) > 1 else ""
		done = " ".join("%s=PLANTED/CAUGHT" % c["job"] for c in part)
		lines = ["# Joint review of batch %s%s" % (number, which), "",
		         "Joint copy: %s (project: %s). Read only; change nothing in the project." % (joint, source), "",
		         "JOINT REVIEW: batch %s; changes: %s" % (number, " ".join(c["job"] for c in part)),
		         "CHANGE SIZES: " + json.dumps(_sizes(part, source, joint), sort_keys=True), "", strict, "",
		         "One row per change. For a change without planted faults, give just its job name.",
		         "Write each finding in faults.md as `JOB | fault or missing-test | PLACE | grade=GRADE | what goes wrong and when, proven or only read`.",
		         "Use critical, major or minor for GRADE. Mark a withdrawn line with ~~ at the start and give the reason.",
		         "When the review is done, faults or none, give the master the file and the counts where applicable `%s`." % done,
		         "Each planted fault must be caught or accepted. Name every miss that cannot matter, with the reason: "
		         '`--accept "JOB=the missed fault | why it is accepted"`; the reason names the file or test that shows it.',
		         "The master records them with `master.py batch fault %s --file FILE` and `master.py batch review %s --done %s`." % (number, number, done), "",
		         "| Change | Tasks | Files | Test |", "|---|---|---|---|"]
		lines += ["| %s | %s | %s | %s |" % (c["job"], " ".join("T%d" % t for t in c["tasks"]), ", ".join(batch_run.files_of(c)),
		                                  c.get("test") or "-") for c in part]
		print(batch_run._write(number, "review-%d.md" % index if len(parts) > 1 else "review.md", lines))
	batch_run._change(number, lambda r: r.update(ordered=[[c["job"] for c in part] for part in parts]))


def done(number, record, counts):
	"""Record the planted and caught faults (`JOB=PLANTED/CAUGHT`) and the accepted misses (`--accept "JOB=fault | why"`); a group of
	which only a part is named is refused."""
	given, accepted = _arguments(counts)
	key = record["project"]
	grouped = groups(record, batch.setting("review_group", key))
	parts = [[c["job"] for c in part] for part in grouped]
	jobs = [job for part in parts for job in part]
	unknown = sorted(set(given) - set(jobs))
	if unknown:
		raise KitError("batch review: no change of batch %s: %s" % (number, ", ".join(unknown)))
	ordered = {job for part in record.get("ordered") or () for job in part}
	if "ordered" in record and batch.setting("review", key) and set(given or jobs) - ordered:	# no order was written: the limits of one review hold here too
		_bounded(number, record, grouped, batch_run.source_of(key), batch_run._folder("batch-" + number))
	overran = review_run.refusal(number, sorted(given) or jobs)
	if overran:
		raise KitError("batch review: that review does not count, so it is not recorded as done: %s" % overran)

	after = {}

	def put(r):
		"""Merge into the fresh record: the reviews of the groups run beside each other."""
		if r.get("state") == "closed":
			raise KitError("batch %s is closed" % number)
		known = dict(r.get("counts") or {})
		plain = set(r.get("no_planted", ()))
		misses = dict(r.get("accepted") or {})
		for job, pair in (given or dict.fromkeys(jobs)).items():
			if pair:
				known[job], misses[job] = pair, accepted.get(job, [])
				plain.discard(job)
			elif job not in known:	# omitting numbers cannot clear an outstanding miss
				plain.add(job)
		wanted = [job for part in parts if not given or set(part) & set(given) for job in part]
		missing = [job for job in wanted if job not in known and job not in plain]
		if missing:
			raise KitError("batch review: review entries missing for: %s (`--done JOB[=PLANTED/CAUGHT] ...`)"
			               % ", ".join(missing))
		r.update(counts=known, reviewed=True, accepted=misses, no_planted=sorted(plain))
		after.update(r)
		return unreviewed(r)
	left = batch_run._change(number, put)
	for line in blockers(number, after):
		print("%s (no pass so: review again, or add `--accept`)" % line)
	if left:
		print("batch %s: still to review: %s" % (number, ", ".join(left)))
