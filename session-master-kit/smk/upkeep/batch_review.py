"""`master.py batch review N`: one review order per group of at most `batch.review_group` changes, and the record of the faults
planted and caught in every change (`--done`)."""
from pathlib import Path
import re

from smk.base.errors import KitError
from smk.session import home
from smk.upkeep import batch
from smk.upkeep import batch_run

STRICT = "templates/review-strict.md"


def groups(record, size):
	"""The changes of the joint copy in groups of at most SIZE, in their order."""
	applied = [c for c in record["changes"] if c.get("applied")]
	return [applied[i:i + size] for i in range(0, len(applied), size)]


def unreviewed(record):
	"""The changes in the joint copy without recorded counts of planted faults."""
	counts = record.get("counts")
	if counts is None:	# recorded by an earlier kit: the whole review or nothing
		return []
	return [c["job"] for c in record["changes"] if c.get("applied") and c["job"] not in counts]


def review(number, record):
	"""Write one review order per group and print their paths."""
	key = record["project"]
	if not batch.setting("review", key):
		print("batch %s: no review for this project (setting batch.review is off)" % number)
		return
	source, joint = batch_run.source_of(key), batch_run._folder("batch-" + number)
	strict = (Path(home.KIT_DIR) / STRICT).read_text(encoding="utf-8").strip()
	parts = groups(record, batch.setting("review_group", key))
	for index, part in enumerate(parts, 1):
		which = " (group %d of %d)" % (index, len(parts)) if len(parts) > 1 else ""
		done = " ".join("%s=PLANTED/CAUGHT" % c["job"] for c in part)
		lines = ["# Joint review of batch %s%s" % (number, which), "",
		         "Joint copy: %s (project: %s). Read only; change nothing in the project." % (joint, source), "", strict, "",
		         "One row per change. Plant your own faults in every change and report for each the number planted and caught.",
		         "Write all findings into one file, one line each: `JOB | fault or missing-test | PLACE | what and where`.",
		         "When the review is done, faults or none, give the master the file and the counts `%s`." % done,
		         "The master records them with `master.py batch fault %s --file FILE` and `master.py batch review %s --done %s`." % (number, number, done), "",
		         "| Change | Tasks | Files | Test |", "|---|---|---|---|"]
		lines += ["| %s | %s | %s | %s |" % (c["job"], " ".join("T%d" % t for t in c["tasks"]), ", ".join(batch_run.files_of(c)),
		                                  c.get("test") or "-") for c in part]
		print(batch_run._write(number, "review-%d.md" % index if len(parts) > 1 else "review.md", lines))


def done(number, record, counts):
	"""Record the planted and caught faults (`JOB=PLANTED/CAUGHT`); a group of which only a part is named is refused."""
	given = {}
	for text in counts:
		found = re.fullmatch(r"(.+)=(\d+)/(\d+)", text)
		if not found or int(found[3]) > int(found[2]):
			raise KitError("batch review: `%s` is not JOB=PLANTED/CAUGHT with CAUGHT up to PLANTED" % text)
		given[found[1]] = [int(found[2]), int(found[3])]
	key = record["project"]
	parts = [[c["job"] for c in part] for part in groups(record, batch.setting("review_group", key))]
	jobs = [job for part in parts for job in part]
	unknown = sorted(set(given) - set(jobs))
	if unknown:
		raise KitError("batch review: no change of batch %s: %s" % (number, ", ".join(unknown)))

	def put(r):
		"""Merge into the fresh record: the reviews of the groups run beside each other."""
		known = dict(r.get("counts") or {}, **given)
		wanted = [job for part in parts if not given or set(part) & set(given) for job in part]
		missing = [job for job in wanted if job not in known]
		if missing or not given and jobs:
			raise KitError("batch review: faults planted and caught are missing for: %s (`--done JOB=PLANTED/CAUGHT ...`)"
			               % ", ".join(missing or jobs))
		r.update(counts=known, reviewed=True)
		return [job for job in jobs if job not in known]
	left = batch_run._change(number, put)
	for job, (planted, _) in given.items():
		if not planted:
			print("no fault planted in %s" % job)
	if left:
		print("batch %s: still to review: %s" % (number, ", ".join(left)))
