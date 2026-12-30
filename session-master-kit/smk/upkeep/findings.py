"""`master.py finding`: the findings of reviews and the verdict on each of them, kept in the ledger.

A finding is one key `V:<id>`; every verdict is a further key `V:<id>/<n>`, so a changed verdict adds one and keeps the earlier ones.
The task and question views, and earlier kits, ignore these keys. A finding without a verdict is a candidate.
"""
import os
from pathlib import Path
import re

from smk.ledger import access
from smk.base import flat
from smk.base.errors import KitError
from smk.session import home
from smk.session import master_lock

USAGE = ('usage: master.py finding add FILE --job REVIEW_JOB [--change JOB] [--task N[,N]] [--by NAME] | '
         'finding verdict ID[,ID] accepted|rejected "REASON" | finding list [--task N] [--job JOB] [--without-verdict]')
KINDS = ("fault", "missing-test")
VERDICTS = ("accepted", "rejected")
GRADES = ("critical", "major", "minor")
LINE = "CHANGE | fault or missing-test | PLACE | grade=GRADE | what is wrong"


def _ledger():
	"""(places, revisions, store) of the ledger package, with its host registered."""
	access.current(flat.submod)
	from smk.ledger import places, revisions, store
	return places, revisions, store


def _number(key):
	"""The id of a finding key or of one of its verdict keys."""
	return int(key[2:].split("/")[0])


def _rows(values):
	"""{id: finding with `state` and `verdicts` (oldest first)} of the ledger values."""
	out, verdicts = {}, []
	for key in list(values):
		if key.startswith("V:"):
			if "/" in key:
				verdicts.append((_number(key), int(key.split("/")[1]), values[key]))
			else:
				out[_number(key)] = dict(values[key], state="candidate", verdicts=[])
	for number, _, verdict in sorted(verdicts, key=lambda v: v[:2]):
		if number in out:
			out[number]["verdicts"].append(verdict)
			out[number]["state"] = verdict["verdict"]
	return out


def read():
	"""Every finding of the ledger by id."""
	places, revisions, _ = _ledger()
	return _rows(revisions.load(places.ledger_path()).values)


def _write(make):
	"""One ledger revision under the ledger lock: MAKE(rows, project of the revision) gives (the keys to put, the result)."""
	places, revisions, store = _ledger()
	path = places.ledger_path()
	store.kit_checkout_guard(path)
	places.ledger_mode()
	os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

	def run():
		"""Read, make and publish while no other writer can."""
		project = home.PROJECTS.current() if home.PROJECTS else "home"
		put, result = make(_rows(revisions.load(path, fresh=True).values), project)
		if put:
			revisions.publish(path, by=(master_lock.read_lock() or {}).get("session_id") or "unknown", project=project,
			                  ts=store.ts_now(), op="finding", put=put)
		return result
	return store._with_ledger_lock(run)


def parse(path):
	"""[(change, kind, place, claim, grade)] of a findings file; one bad line refuses the whole file."""
	try:
		text = Path(path).read_text(encoding="utf-8-sig")
	except (OSError, UnicodeError) as ex:
		raise KitError("finding: cannot read %s (%s)" % (path, ex)) from ex
	out, bad = [], []
	for number, line in enumerate(text.splitlines(), 1):
		if not line.strip() or line.lstrip().startswith(("#", "~~")) or re.match(r"(?i)^\s*no fault so far\b", line):
			continue
		cells = [c.strip() for c in line.split("|", 3)]
		grade = "major"
		if len(cells) == 4 and cells[3].startswith("grade=") and "|" in cells[3]:
			# Only the marked field is a grade. Older claims can contain pipes.
			field, _, claim = cells[3].partition("|")
			grade, cells[3] = field[6:].strip(), claim.strip()
		if len(cells) == 4 and all(cells) and cells[1] in KINDS and grade in GRADES:
			out.append((*cells, grade))
		else:
			bad.append(str(number))
	if bad or not out:
		raise KitError("finding: %s: %s; a line is `%s`" % (path, "bad line(s) " + ", ".join(bad) if bad else "no finding", LINE))
	return out


def add(review, found, by, reuse=False):
	"""Record the findings FOUND [{tasks, change, place, claim, kind}] of the review job REVIEW in one write -> their ids. REUSE: a
	finding of this review with the same change, place, claim and grade and no verdict yet is taken instead of a new one."""
	places, _, store = _ledger()

	def make(rows, project):
		"""Give each finding the next free id; one without a task names the project, which else its tasks give."""
		known = {(r["review"], r["change"], r["place"], r["claim"], r.get("grade", "major")): n for n, r in rows.items() if reuse and r["state"] == "candidate"}
		number, put, ids = max(rows, default=0), {}, []
		for row in found:
			old = known.get((review, row["change"], row["place"], row["claim"], row.get("grade", "major")))
			if old is None:
				number += 1
				own = {} if row["tasks"] else {"project_id": project}
				put["V:%d" % number] = dict(row, id=number, review=review, by=by, ts=store.ts_now(), **own)
			ids.append(number if old is None else old)
		return put, ids
	return _write(make)


def verdict(ids, value, reason, by):
	"""Append the verdict VALUE on the findings IDS; one equal to the present verdict and reason is left as it is -> the ids written."""
	if value not in VERDICTS or not reason.strip():
		raise KitError("finding verdict: give accepted or rejected and a reason")
	_, _, store = _ledger()

	def make(rows, _project):
		"""Refuse unknown ids before anything is written."""
		unknown = [str(n) for n in ids if n not in rows]
		if unknown:
			raise KitError("finding verdict: no finding " + ", ".join(unknown))
		put = {}
		for number in ids:
			old = rows[number]["verdicts"]
			if not old or (old[-1]["verdict"], old[-1]["reason"]) != (value, reason):
				put["V:%d/%d" % (number, len(old) + 1)] = {"verdict": value, "reason": reason, "by": by, "ts": store.ts_now()}
		return put, [_number(key) for key in put]
	return _write(make)


def counts(rows):
	"""The counts line of the findings ROWS."""
	states = [r["state"] for r in rows]
	return "%d candidate(s): %d accepted, %d rejected, %d without a verdict" % (
		len(states), states.count("accepted"), states.count("rejected"), states.count("candidate"))


def _closed(review, batches, agents):
	"""True when the review job REVIEW is over: a batch review once its batch passed, closed or is gone, an agent once no entry of it runs."""
	number = re.fullmatch(r"batch-(\d+)", review)
	if number:
		return batches.get(number[1], {}).get("state", "installed") in ("passed", "installed", "closed")
	return all(e.get("done") for e in agents if e.get("agent") == review)


def open_line():
	"""One line for the findings of closed reviews that have no verdict, else None."""
	open_rows = [r for r in read().values() if r["state"] == "candidate"]
	if not open_rows:
		return None
	from smk.session import running
	from smk.upkeep import batch
	batches, agents = batch.read()["batches"], [e for e in running.read_procs() if e.get("kind") == "agent"]
	done = [r for r in open_rows if _closed(r["review"], batches, agents)]
	if not done:
		return None
	return "%d finding(s) of closed reviews without a verdict (%s); see `master.py finding list --without-verdict`" % (
		len(done), ", ".join(sorted({r["review"] for r in done})))


def _take(args, flag):
	"""Remove FLAG and its value from ARGS; return the value or None."""
	if flag not in args:
		return None
	at = args.index(flag)
	if at + 1 >= len(args) or args[at + 1].startswith("--"):
		raise KitError(USAGE)
	value = args[at + 1]
	del args[at:at + 2]
	return value


def _ids(text, letter):
	"""[numbers] of `3,4`; each may start with LETTER (`T` tasks, `V` findings), another letter is refused."""
	one = "[%s%s]?\\d+" % (letter, letter.lower())
	if not re.fullmatch("%s(,%s)*" % (one, one), text):
		raise KitError(USAGE)
	return [int(n.lstrip(letter + letter.lower())) for n in text.split(",")]


def _master_name():
	"""The name of the master lock."""
	return (master_lock.read_lock() or {}).get("name") or "master"


def _add_command(args):
	"""`finding add FILE`: open to every session, since a candidate changes no task or question."""
	review, change, tasks, by = (_take(args, flag) for flag in ("--job", "--change", "--task", "--by"))
	if len(args) != 1 or not review:
		raise KitError(USAGE)
	from smk.agents import registry
	found = []
	for job, kind, place, claim, grade in parse(args[0]):
		job = (change or "?") if job == "-" else job
		found.append({"tasks": _ids(tasks, "T") if tasks else registry.infer_tasks(job)[0], "change": job, "place": place, "claim": claim, "kind": kind, "grade": grade})
	ids = add(review, found, by or review)
	print("recorded %d finding(s): %s" % (len(ids), ",".join(map(str, ids))))


def cli(_name, args):
	"""Entry of `master.py finding`."""
	args = list(args)
	if "--project" in args:
		_take(args, "--project")
	verb = args.pop(0) if args else None
	if verb == "add":
		return _add_command(args)
	if verb == "verdict" and len(args) >= 3:
		_ledger()[2].master_only_write("the verdicts on findings")
		written = verdict(_ids(args[0], "V"), args[1], " ".join(args[2:]), _master_name())
		print("verdict %s on %d finding(s)" % (args[1], len(written)))
		return None
	if verb != "list":
		raise KitError(USAGE)
	task, job = _take(args, "--task"), _take(args, "--job")
	without = "--without-verdict" in args
	if args != (["--without-verdict"] if without else []):
		raise KitError(USAGE)
	wanted = None if task is None else set(_ids(task, "T"))
	rows = [r for _, r in sorted(read().items())
	        if (wanted is None or wanted & set(r["tasks"])) and (job is None or job in (r["review"], r["change"]))]
	for r in rows:
		if without and r["state"] != "candidate":
			continue
		last = r["verdicts"][-1] if r["verdicts"] else None
		grade = "[%s] " % r.get("grade", "major") if r["review"].startswith("batch-") or r.get("grade", "major") != "major" else ""
		print("%s%d %s %s | %s %s | %s | %s: %s%s" % (grade, r["id"], r["state"], r["kind"], r["review"], r["change"],
		      " ".join("T%d" % t for t in r["tasks"]) or "-", r["place"], r["claim"],
		      " | %s, %s: %s" % (last["by"], last["ts"][:16], last["reason"]) if last else ""))
	print(counts(rows))
	return None
