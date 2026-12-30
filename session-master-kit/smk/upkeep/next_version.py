"""The next version (command `next`): every finished agent's patch is joined to a private tree at once.

<state folder>/next/<project>/tree starts as the project at `next reset` (run it after an install). `agent-done` applies the job's patch to
it, three-way where needed. A patch which conflicts or is refused is left out and named. Running agents whose copy changed one of the
joined code files get one message; nothing changes their copies and no test is started."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

from smk.base.binding import for_master
from smk.ledger import access
from smk.base import flat
from smk.base import platform_compat as PC
from smk.base.errors import KitError
from smk.copies import job_patch, joining
from smk.copies import patches as P

USAGE = "usage: master.py next show | add PATCH | reset  [--project KEY]"
OVERVIEWS = ("CHANGELOG.md", "INSTRUCTIONS.md", "ARCHITECTURE.md", "DASHBOARD-API.md", "README.md")	# not worth a warning
FULL_COPY_MAX = 200 << 20	# without copy-on-write clones a larger project gets no next version


def _copies():
	from smk.copies import copies
	return for_master(copies, flat.submod)


def _home():
	from smk.session import home
	return home


def folder(project):
	return os.path.join(_home().STATE, "next", project)


def enabled(project):
	"""The setting copies.next of PROJECT (on unless switched off)."""
	return _copies().project_cfg(project).get("next") is not False


def source_of(project):
	home = _home()
	row = home.PROJECTS.rows.get(project) if home.PROJECTS and project != "home" else None
	if project != "home" and row is None:
		raise ValueError("unknown project %s" % project)
	return _copies().default_source(row["folder"] if row else None)


def _load(project):
	try:
		with open(os.path.join(folder(project), "state.json"), encoding="utf-8") as fh:
			return json.load(fh)
	except FileNotFoundError:	# any other error stops the command: without its state the tree would count as half made
		return {"rows": [], "warned": []}


def _save(project, state):
	PC.state_files().write_file(os.path.join(folder(project), "state.json"), json.dumps(state, indent=1))


def _locked(project):
	os.makedirs(folder(project), exist_ok=True)
	return PC.state_files().locked(os.path.join(folder(project), "next"), 30)


def _recover(project):
	"""Finish a swap of the tree which stopped half way; one which was not recorded ("swapping" in the state) is taken back. A tree whose
	making stopped (no "made" in the state) is removed."""
	tree, state = os.path.join(folder(project), "tree"), _load(project)
	if state.get("swapping") and os.path.isdir(tree + ".old") and os.path.isdir(tree):
		shutil.rmtree(tree + ".work", ignore_errors=True)
		PC.replace_atomic(tree, tree + ".work")
	if not os.path.isdir(tree) and os.path.isdir(tree + ".old"):
		PC.replace_atomic(tree + ".old", tree)
	for left in (tree + ".old", tree + ".work") + (() if state.get("made") else (tree,)):
		shutil.rmtree(left, ignore_errors=True)


def _install_swapped(tree, original, result, sources):
	"""Install the joined files into a copy of TREE and swap it in: a failed or stopped install leaves the tree as it was. The former tree
	stays as TREE.old until the join is recorded."""
	work, old = tree + ".work", tree + ".old"
	joining.copy_folder(tree, work, exclude=())
	try:
		P._install(Path(work), original, result, sources)
		PC.replace_atomic(tree, old)
		PC.replace_atomic(work, tree)
	finally:
		shutil.rmtree(work, ignore_errors=True)


def _make(project):
	"""Make the tree from the project; return None, or the reason why there is none."""
	C, home = _copies(), _home()
	source = source_of(project)
	tree = os.path.join(folder(project), "tree")
	if C.fast_copies(target=folder(project))["state"] != "on" and C.size_above(source, tree, FULL_COPY_MAX):
		return "the project is too large to copy without copy-on-write clones"
	joining.copy_folder(source, tree, exclude=(home.STATE, C.copies_dir()))
	_save(project, {"source": os.path.realpath(source), "made": time.strftime("%Y-%m-%d %H:%M:%S"), "rows": [], "warned": []})
	return None


def reset(project):
	with _locked(project):
		for name in ("/tree", "/tree.old", "/tree.work"):
			shutil.rmtree(folder(project) + name, ignore_errors=True)
		shutil.rmtree(folder(project) + "/patches", ignore_errors=True)
		_save(project, {"rows": [], "warned": []})
		return _make(project)


def _keep_patch(project, patch, job, data=None):
	"""Keep the patch (DATA: its bytes, when the caller has read them) and its start versions: the work folder of the job is removed later."""
	top = Path(folder(project)) / "patches"
	top.mkdir(parents=True, exist_ok=True)
	kept, n = top / (job + ".patch"), 1
	while kept.exists():
		n += 1
		kept = top / ("%s.%d.patch" % (job, n))
	data = Path(patch).read_bytes() if data is None else data
	joining.write_new(kept, data)
	start = joining.start_folder(patch)
	if start.is_dir():	# only the files the patch changes, never through a link: the folder is the agent's
		joining.start_dir(kept).mkdir()
		for old, _new, _mode, _hunks in P._file_patches(data):
			if old is not None and (source := P._target_file(start, old)).is_file():
				joining.write_new(P._target_file(joining.start_dir(kept), old), source.read_bytes())
	return str(kept)


def add(project, patch, job, checked=None):
	"""Join PATCH of JOB to the next version and warn running agents; return the report lines. CHECKED: the sha256 the patch must have."""
	data = Path(patch).read_bytes()
	sha = hashlib.sha256(data).hexdigest()
	if checked and sha != checked:
		return ["next: %s NOT joined: %s is not the file that `job-patch make` checked" % (job, patch)]
	with _locked(project):
		_recover(project)
		state = _load(project)
		tree = os.path.join(folder(project), "tree")
		if not os.path.isdir(tree):
			why = _make(project)
			if why:
				return ["next: no next version: %s" % why]
			state = _load(project)
		state.pop("swapping", None)
		if any(r["sha"] == sha and r["status"] == "joined" for r in state["rows"]):
			return ["next: %s is joined already" % job]
		kept = _keep_patch(project, patch, job, data)
		row = {"job": job, "patch": kept, "sha": sha, "files": [], "note": "", "date": time.strftime("%Y-%m-%d %H:%M:%S")}
		join = joining.Join(tree)
		join.project = project
		try:
			with _copies().target_lock(Path(tree)):
				original, result, sources = P._plan(Path(tree), [kept], join)
				row["files"] = sorted(rel for rel in result if original[rel] != result[rel])
				if join.conflicts:
					row.update(status="conflict", note="; ".join(sorted({c["path"] for c in join.conflicts})))
				else:
					_save(project, dict(state, swapping=True))
					_install_swapped(tree, original, result, sources)
					row["status"] = "joined"
		except (OSError, ValueError, _copies().MergeStop) as ex:
			row.update(status="refused", note=str(ex).splitlines()[0][:200])
		state["rows"].append(row)
		if row["status"] == "joined":
			_save(project, state)
			shutil.rmtree(tree + ".old", ignore_errors=True)
		else:
			_save(project, dict(state, swapping=True))
			with contextlib.suppress(OSError):	# in use: TREE.old stays, the next command puts it back
				_recover(project)
			return ["next: %s NOT joined (%s: %s); patch %s" % (job, row["status"], row["note"], kept)]
		out = ["next: %s joined, %d file(s)" % (job, len(row["files"]))]
		told = warn(project, state, job, kept, row["files"])
		_save(project, state)
	return out + (["next: told %s" % ", ".join(told)] if told else [])


def _send(name, entry, text):
	"""Put TEXT into the mailbox of a running agent process, else queue it for the master to forward."""
	from smk.agents import mailbox
	from smk.session import agent_asks
	work, home = entry.get("work_dir"), _home()
	box = mailbox.box_of(work) if work else None
	provider = home.P.get_provider(home.P.canonical_provider(entry.get("provider")))
	if box and (box / "new").is_dir() and provider and provider.AGENT_MAIL and agent_asks.alive(entry):
		mailbox.send(box, text, mailbox.run_of(box), agent=name)
		return
	from smk.agents import agent_messages
	messages = for_master(agent_messages, flat.submod)
	messages.send(name, text, messages.run_id(entry), messages._route(entry)["mode"])


def _agents():
	from smk.session import running
	return running.read_procs()


def warn(project, state, job, patch, files):
	"""Send one message to each running agent whose copy changed one of the joined code FILES, once per pair of jobs."""
	C = _copies()
	files = {f for f in files if os.path.basename(f) not in OVERVIEWS}
	told = []
	if not files:
		return told
	copies = C.read_registry()
	for entry in _agents():
		name = entry.get("agent")
		if entry.get("kind") != "agent" or entry.get("done") or entry.get("ended") or name == job or [name, job] in state["warned"]:
			continue
		info = copies.get(name)
		if not info or os.path.realpath(info.get("source") or "") != state.get("source"):
			continue
		try:
			common = sorted(files & {c["path"] for c in C.scan_changes(C.copy_info(name))})
			if not common:
				continue
			_send(name, entry, "The finished job %s also changed %s, which your copy changes. Its patch: %s. Nothing changed your "
			                   "copy; you decide whether to take its change over now." % (job, ", ".join(common[:10]), patch))
		except Exception as ex:	# a warning is a help only: never let it stop the join
			print("next: %s not told: %s" % (name, ex), file=sys.stderr)
			continue
		state["warned"].append([name, job])
		told.append(name)
	return told


def _job_patches(work, since):
	"""The patch files at the top of the work folder, written during this run."""
	try:
		names = sorted(os.listdir(work))
	except OSError:
		return []
	paths = [os.path.join(work, n) for n in names if n.endswith(".patch") and n.lower() != job_patch.RESERVED]
	return [p for p in paths if os.path.isfile(p) and (since is None or os.path.getmtime(p) >= since)]


def _candidates(job, work, project):
	"""Where the start of a file of JOB can be: its copy's base, folders of its work folder, the project."""
	def get(rel):
		C = _copies()
		if job in C.read_registry():
			yield C._base_text(job, rel)
		tops = [p for p in Path(work).glob("*") if p.is_dir() and not p.is_symlink() and p.suffix != ".start"]
		tops += [p for top in tops for p in top.glob("*") if p.is_dir() and not p.is_symlink()]
		tops.sort(key=lambda p: (not any(w in p.name for w in ("base", "orig", "old")), str(p)))
		for top in tops + [Path(source_of(project))]:
			path = top / rel
			if path.is_file() and not path.is_symlink():
				yield path.read_bytes()
	return get


def at_agent_done(job, project, work, since=None, refused=None):
	"""Save the start versions of the job's patches and join its patch to the next version; return the report lines. REFUSED: why this job's
	work is not to be joined. With a record of `job-patch make` only a hand-over that is in order is joined, and only the checked bytes."""
	found = _job_patches(work, since) if work else []
	try:
		known = job_patch.record(job, work) if found else None
	except ValueError as ex:
		return ["next: %s: none joined: %s" % (job, ex)]
	if known:	# the checked patch of `job-patch make`, no other; asked by its name, as the file system compares names
		path = os.path.join(work, known.get("patch") or "")
		found = [path] if os.path.isfile(path) and (since is None or os.path.getmtime(path) >= since) else []
	if not found:
		return []
	out = []
	for patch in found:
		try:
			_saved, missing = joining.save_starts(patch, _candidates(job, work, project))
		except (OSError, ValueError) as ex:
			out.append("next: %s: no start versions: %s" % (os.path.basename(patch), ex))
			continue
		if missing:
			out.append("next: %s: no start version for %s" % (os.path.basename(patch), ", ".join(missing[:5])))
	if not enabled(project):
		return out
	why = refused or (job_patch.problem(job, work) if known else None)
	if why:
		return out + ["next: %s NOT joined: %s" % (job, why)]
	if len(found) > 1:
		return out + ["next: %d patches in %s, none joined; `master.py next add PATCH` joins one" % (len(found), work)]
	return out + add(project, found[0], job, checked=known.get("sha") if known else None)


def show(project):
	state = _load(project)
	print("next version of %s: %s" % (project, "made %s" % state["made"] if state.get("made") else "none yet"))
	for status in ("joined", "conflict", "refused"):
		rows = [r for r in state["rows"] if r["status"] == status]
		print("%s: %d" % (status, len(rows)))
		for r in rows:
			print("  %s  %s  %s%s" % (r["date"], r["job"], r["patch"], "  (%s)" % r["note"] if r["note"] else ""))
	if state.get("made"):
		print("tree: %s" % os.path.join(folder(project), "tree"))


def cli(_name, args):
	"""Entry of `master.py next`."""
	project = _home().asked_project() or "home"
	try:
		if args[:1] in (["add"], ["reset"]):
			access.current(flat.submod).master_only_write("next %s" % args[0])
		if args == ["show"]:
			show(project)
		elif args == ["reset"]:
			why = reset(project)
			print("next: %s" % why if why else "next: new tree of %s" % project)
		elif len(args) == 2 and args[0] == "add":
			patch = os.path.abspath(args[1])
			print("\n".join(add(project, patch, Path(patch).stem)))
		else:
			raise KitError(USAGE, code=2)
	except (OSError, ValueError, _copies().MergeStop) as ex:
		raise KitError("next: %s" % ex) from ex
