#!/usr/bin/env python3
"""Update of the package layout: the released flat kit (11.9.0) -> this kit -> `install --rollback`, the same killed after several numbers of
replaced files and started again, with a changed retired file, with and without --prune. Trees are compared byte for byte (the manual
INSTRUCTIONS.md and project-owned folders left out). The old kit comes from SMK_OLD_KIT (a checkout root) or `git archive` of the release
commit in SMK_GIT_REPO (default: this checkout); SKIP without both. Temporary folders only."""
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
from itlib import Skip, TMP, ROOT, temp_project, wrap

RELEASE_COMMIT = "87a8097"	# 11.9.0, the last flat layout
GIT_REPO = os.environ.get("SMK_GIT_REPO") or ROOT
KILLS = (1, 3, 40, 60, 66, 70, 75)	# os.replace calls after which the install is killed


def _old_root():
	"""Checkout root of the flat 11.9.0 kit."""
	if os.environ.get("SMK_OLD_KIT"):
		return os.environ["SMK_OLD_KIT"]
	if not shutil.which("git"):
		raise Skip("git not installed and SMK_OLD_KIT not set")
	r = subprocess.run(["git", "-C", GIT_REPO, "archive", "--format=tar", RELEASE_COMMIT], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
	if r.returncode:
		raise Skip("no commit %s in %s (SMK_OLD_KIT names a checkout of 11.9.0)" % (RELEASE_COMMIT, GIT_REPO))
	folder = os.path.join(TMP, "old-flat")
	with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
		tar.extractall(folder)
	return folder


def _update_package():
	"""Run all update checks; raise AssertionError naming the failed ones."""
	OLD = _old_root()
	NEW = temp_project("source")
	T = os.path.join(TMP, "update-package")
	os.makedirs(T + "/home")
	ENV = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "SESSION_MASTER", "MASTER_"))}
	ENV.update(HOME=T + "/home", MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", MASTER_NO_PLUGINS="1", PYTHONIOENCODING="utf-8")
	fails = []

	def ok(c, w, d=""):
		"""Record a failed check."""
		if not c:
			fails.append("%s: %s" % (w, str(d)[-300:]))

	def tree(kit):
		"""{relative path: sha256} of the kit files in KIT."""
		out = {}
		for r, ds, fs in os.walk(kit):
			ds[:] = [d for d in ds if d not in (".state", "__pycache__", "plugins", "briefs")]
			for f in fs:
				if f == ".DS_Store" or (f == "INSTRUCTIONS.md" and r == kit):
					continue
				p = os.path.join(r, f)
				with open(p, "rb") as fh:
					out[os.path.relpath(p, kit)] = hashlib.sha256(fh.read()).hexdigest()
		return out

	def project(name, root):
		"""A project folder with the kit of ROOT installed by copying."""
		p = os.path.join(T, name)
		os.makedirs(p + "/.claude")
		shutil.copytree(os.path.join(root, "session-master-kit"), p + "/session-master-kit", ignore=shutil.ignore_patterns(".state", "__pycache__", "plugins", "briefs"))
		return p

	def run(kitroot, proj, *args):
		"""`master.py install PROJ ARGS` of the kit in KITROOT -> (exit code, output)."""
		e = dict(ENV, CLAUDE_PROJECT_DIR=proj, CLAUDE_MASTER_DIR=proj + "/state", SESSION_MASTER_PROJECT_DIR=proj)
		r = subprocess.run([sys.executable, "-I", kitroot + "/session-master-kit/master.py", "install", proj] + list(args), cwd=proj, env=e,
		                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
		return r.returncode, r.stdout.decode("utf-8", "replace")

	old_tree = tree(OLD + "/session-master-kit")
	# 1. update + rollback
	p = project("a", OLD)
	rc, out = run(NEW, p)
	ok(rc == 0, "update 11.9.0 -> new exits 0", out)
	k = p + "/session-master-kit"
	new_tree = tree(NEW + "/session-master-kit")
	with open(NEW + "/session-master-kit/VERSION", encoding="utf-8") as f:
		current = f.read().strip()
	guide = "UPGRADE-11.9.0-%s.md" % current
	with open(os.path.join(k, guide), "rb") as f:
		notes = f.read()
	ok(notes.startswith(("# Upgrade from 11.9.0 to %s\n" % current).encode("utf-8")), "upgrade guide names the version range")
	# The generated guide remains part of project history across rollback and retries.
	new_tree[guide] = hashlib.sha256(notes).hexdigest()
	rollback_tree = dict(old_tree, **{guide: new_tree[guide]})
	ok(tree(k) == new_tree, "installed tree equals the new kit (readers/ gone, smk/ there)", sorted(set(tree(k).items()) ^ set(new_tree.items()))[:4])
	ok(not os.path.exists(k + "/readers"), "old readers/ folder moved away")
	lines = [l for l in out.splitlines() if l.startswith(("new ", "updated "))]
	idx = {l.split("session-master-kit/", 1)[1]: i for i, l in enumerate(lines)}
	ok(idx and idx.get("smk/__init__.py", 99) < idx.get("kit_loader.py", -1) < idx.get("master.py", -1) if "master.py" in idx else True, "package before loader before entry files")
	ok(os.path.exists(k + "/smk/base/platform_compat.py"), "package present")
	rc2, o2 = run(NEW, p); ok(rc2 == 0 and "0 new, 0 updated" in o2, "second update changes nothing", o2)
	rc3, o3 = run(NEW, p, "--rollback")
	ok(rc3 == 0, "rollback exits 0", o3)
	ok(tree(k) == rollback_tree, "rollback restores 11.9.0 byte for byte and keeps the guide", sorted(set(tree(k).items()) ^ set(rollback_tree.items()))[:4])
	v = subprocess.run([sys.executable, "-I", k + "/master.py", "version"], env=dict(ENV, CLAUDE_PROJECT_DIR=p, CLAUDE_MASTER_DIR=p + "/state"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=p)
	ok(v.returncode == 0, "rolled-back kit runs", v.stdout)
	# 2. leftovers: a changed retired file stays; with --prune it moves to pruned
	p = project("b", OLD); k = p + "/session-master-kit"
	open(k + "/readers/java.py", "a").write("\n# edited\n")
	rc, out = run(NEW, p)
	ok(rc == 0 and os.path.exists(k + "/readers/java.py") and not os.path.exists(k + "/readers/base.py"), "changed retired file stays, unchanged ones leave", out)
	ok("readers/java.py" in out and "installed only" in out, "the staying file is reported", out)
	rc, out = run(NEW, p, "--prune")
	ok(rc == 0 and not os.path.exists(k + "/readers/java.py"), "--prune moves the changed retired file away", out)
	rc, out = run(NEW, p, "--rollback")
	ok(rc == 0 and os.path.exists(k + "/readers/java.py") and not os.path.exists(k + "/readers/base.py"), "rollback of the prune brings back the changed file only", out)
	p = project("b2", OLD); k = p + "/session-master-kit"
	open(k + "/readers/java.py", "a").write("\n# edited\n")
	rc, out = run(NEW, p)
	rc, out = run(NEW, p, "--rollback")
	ok(rc == 0 and os.path.exists(k + "/readers/base.py") and "# edited" in open(k + "/readers/java.py").read(), "rollback brings the moved-away files back, the edited one stays edited", out)
	# 3. interrupted: kill after N copied files, rerun
	for n in (1, 3, 40, 60, 66, 70, 75):
	    p = project("c%d" % n, OLD); k = p + "/session-master-kit"
	    code = ("import os,sys,runpy\n"
	            "cnt=[0]\n_ow=os.replace\n"
	            "def rp(a,b,*x,**y):\n"
	            "    r=_ow(a,b,*x,**y); cnt[0]+=1\n"
	            "    if cnt[0]>=%d: os._exit(9)\n"
	            "    return r\n"
	            "os.replace=rp\n"
	            "sys.argv=[%r,'install',%r]\n"
	            "runpy.run_path(%r,run_name='__main__')\n") % (n, NEW + "/session-master-kit/master.py", p, NEW + "/session-master-kit/master.py")
	    e = dict(ENV, CLAUDE_PROJECT_DIR=p, CLAUDE_MASTER_DIR=p + "/state", SESSION_MASTER_PROJECT_DIR=p)
	    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=p, env=e, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
	    mid = tree(k)
	    runs = subprocess.run([sys.executable, "-I", k + "/master.py", "version"], env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=p)
	    ok(r.returncode == 9 and mid != old_tree, "n=%d: install killed after %d files (%d)" % (n, n, r.returncode), r.stdout)
	    ok(runs.returncode == 0, "n=%d: the half-updated kit still runs `version`" % n, runs.stdout)
	    rc, out = run(NEW, p)
	    ok(rc == 0 and tree(k) == new_tree, "n=%d: the next install finishes the update" % n, out)
	    rc, out = run(NEW, p, "--rollback")
	    ok(rc == 0 and tree(k) == rollback_tree, "n=%d: rollback restores 11.9.0 and keeps the guide" % n, out)
	assert not fails, "; ".join(fails)
	shutil.rmtree(T, ignore_errors=True)
	return "11.9.0 -> this kit: update, rollback, %d interrupted installs, changed retired file, --prune" % len(KILLS)


_check = wrap(_update_package)
_check.time_limit = 900 if os.name == "nt" else 240	# the Windows box needed more than the default 60 s (about 70 s for the install runs alone)
CHECKS = [("update_package_layout", _check)]
