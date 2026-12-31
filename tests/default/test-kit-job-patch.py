"""job-patch: the patch hand-over of a job's work folder, and its refusals in agent-done and merge-copies."""
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402
sys.path.pop(0)

ok = tkit.ok


def main():
	project = tkit.temp_project("job-patch-")
	try:
		root = project.proj
		master = os.path.join(tkit.copy_kit(os.path.join(root, "session-master-kit")), "master.py")

		def run(*args):
			code, out, err = tkit.run_script(master, *args, env=project.env, cwd=root)
			return code, out + err

		source = os.path.join(root, "src")
		for rel, data in (("a.txt", b"one\ntwo\n"), ("b.txt", b"three"), ("sub/gone.txt", b"x\n"), ("empty.txt", b"")):
			tkit.write(os.path.join(source, rel), data)

		def job(name):
			code, text = run("agent-add", "--from", "master", name, "make a patch", "--status", "status-%s.md" % name)
			ok(code == 0, "agent registered", text)
			code, text = run("job-patch", "base", name, source)
			ok(code == 0, "base and tree made", text)
			work = text.split(" made from")[0].split("job-patch: ", 1)[-1].split("/base and ")[0]
			return work, os.path.join(work, "base"), os.path.join(work, "tree")

		work, base, tree = job("good")
		code, text = run("job-patch", "make", "good")
		ok(code == 1 and "nothing to write" in text, "no changes: no patch is written", text)
		tkit.write(os.path.join(tree, "a.txt"), b"one\n2\n")
		tkit.write(os.path.join(tree, "b.txt"), b"three\nfour")
		tkit.write(os.path.join(tree, "new/n.txt"), b"n\n")
		tkit.write(os.path.join(tree, "new/none.txt"), b"")
		os.remove(os.path.join(tree, "sub/gone.txt"))
		os.remove(os.path.join(tree, "empty.txt"))
		code, text = run("agent-done", "good")
		ok(code != 0 and "no patch" in text and "job-patch make good" in text, "agent-done refuses changes without a patch", text)
		code, text = run("job-patch", "make", "good")
		ok(code == 0 and "6 file(s)" in text, "patch written and checked", text)
		patch = os.path.join(work, "good.patch")
		with open(patch, "rb") as stream:
			whole = stream.read()
		for label, data, word in (("empty", b"", "is empty"), ("partial", whole[:whole.index(b"diff --git a/b.txt")], "does not give tree/"),
		                          ("foreign", b"--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-nine\n+ten\n", "does not apply")):
			tkit.write(patch, data)
			code, text = run("agent-done", "good")
			ok(code != 0 and word in text, "agent-done refuses the %s patch" % label, text)
		tkit.write(patch, whole)

		# base/ changed after the copy (what a patch program run inside base/ does): every place refuses
		shutil.copyfile(os.path.join(tree, "a.txt"), os.path.join(base, "a.txt"))
		for command in (("job-patch", "check", "good"), ("job-patch", "make", "good"), ("agent-done", "good")):
			code, text = run(*command)
			ok(code != 0 and "base/ changed after the copy: a.txt" in text, "%s refuses a changed base/" % " ".join(command[:2]), text)
		with open(patch, "rb") as stream:
			ok(stream.read() == whole, "the good patch is not overwritten")
		shutil.rmtree(base)
		shutil.copytree(tree, base)
		code, text = run("job-patch", "make", "good")
		ok(code == 1 and "base/ changed" in text, "base/ replaced by tree/: no empty patch over the good one", text)
		code, text = run("job-patch", "base", "good", source)
		ok(code == 1 and "made once" in text, "a base is not made again", text)
		shutil.rmtree(base)
		shutil.copytree(source, base)
		code, text = run("job-patch", "check", "good")
		ok(code == 0 and "in order" in text, "restored base/: in order", text)

		code, text = run("copy", "good", "--source", source)
		ok(code == 0, "a kit copy of the job", text)
		tkit.write(patch, b"")
		code, text = run("merge-copies", "good", "--no-test", "--dry-run")
		ok(code != 0 and "patch refused" in text and "is empty" in text, "merge-copies refuses the job's patch", text)
		tkit.write(patch, whole)
		code, text = run("merge-copies", "good", "--no-test", "--dry-run")
		ok(code == 0, "merge-copies goes on with a good patch", text)
		code, text = run("agent-done", "good")
		ok(code == 0, "agent-done closes the job with a good patch", text)

		# hand-overs that cannot be sure are refused, and the good patch stays
		work, base, tree = job("sure")
		script = os.path.join(tree, "a.txt")
		tkit.write(script, b"one\n2\n")
		patch = os.path.join(work, "sure.patch")
		tkit.write(patch + ".new", b"mine\n")
		code, text = run("job-patch", "make", "sure")
		ok(code == 0, "patch written", text)
		ok(os.path.isfile(patch + ".new") and open(patch + ".new", "rb").read() == b"mine\n", "a file named FILE.patch.new stays")
		with open(patch, "rb") as stream:
			good = stream.read()

		def kept(label):
			with open(patch, "rb") as stream:
				ok(stream.read() == good, label + ": the good patch is not replaced")

		os.mkdir(os.path.join(work, "taken.patch"))
		code, text = run("job-patch", "make", "sure", "taken.patch")
		ok(code == 1, "a patch that cannot be placed is refused", text)
		code, text = run("job-patch", "check", "sure")
		ok(code == 0, "the former patch is still the hand-over", text)
		kept("name taken by a folder")
		os.rmdir(os.path.join(work, "taken.patch"))

		code, text = run("job-patch", "make", "sure", "unmerged.patch")
		ok(code == 1 and "name of the kit" in text, "the reserved name is refused", text)
		os.rename(tree, tree + ".away")
		for command in (("job-patch", "make", "sure"), ("job-patch", "check", "sure"), ("agent-done", "sure")):
			code, text = run(*command)
			ok(code != 0 and "is gone" in text, "%s refuses a missing tree/" % " ".join(command[:2]), text)
		kept("missing tree/")
		os.rename(tree + ".away", tree)
		os.rename(work, work + ".away")
		for command in (("job-patch", "check", "sure"), ("agent-done", "sure")):
			code, text = run(*command)
			ok(code != 0 and "is gone" in text, "%s refuses a moved work folder" % command[0], text)
		os.rename(work + ".away", work)
		if os.name != "nt" and os.geteuid():
			sub = os.path.join(tree, "sub")
			os.chmod(sub, 0)
			try:
				for command in (("job-patch", "make", "sure"), ("job-patch", "check", "sure")):
					code, text = run(*command)
					ok(code == 1 and "sub" in text and "Traceback" not in text, "%s refuses an unreadable folder" % command[1], text)
			finally:
				os.chmod(sub, 0o755)
			kept("unreadable folder")
		if os.name != "nt":
			mode = os.stat(script).st_mode
			os.chmod(script, mode | 0o100)
			for command in (("job-patch", "make", "sure"), ("job-patch", "check", "sure"), ("agent-done", "sure")):
				code, text = run(*command)
				ok(code != 0 and "executable bit changed: a.txt" in text, "%s refuses a changed mode" % " ".join(command[:2]), text)
			os.chmod(script, mode)
		# the record that cannot be read is no absent record
		records = [os.path.join(f, n) for f, _, names in os.walk(project.state) for n in names if n == "sure.json" and os.path.basename(f) == "patch"]
		ok(len(records) == 1, "the record of the job", str(records))
		with open(records[0], "rb") as stream:
			recorded = stream.read()
		os.remove(patch)
		tkit.write(records[0], b"{")
		code, text = run("job-patch", "check", "sure")
		ok(code == 1 and "cannot be read" in text, "a damaged record is refused", text)
		tkit.write(records[0], recorded)
		# only the patch of make counts
		tkit.write(os.path.join(work, "other.patch"), good)
		code, text = run("job-patch", "check", "sure")
		ok(code == 1 and "no patch of" in text, "another patch is no hand-over", text)
		tkit.write(patch, good)

		# an agent writes only for its own job
		other = dict(project.env, SMK_AGENT_JOB="someone")
		for command in (("job-patch", "make", "sure"), ("job-patch", "base", "newjob", source)):
			code, out, err = tkit.run_script(master, *command, env=other, cwd=root)
			ok(code == 1 and "your own job" in out + err, "another agent may not %s" % command[1], out + err)
		kept("another agent")
		code, out, err = tkit.run_script(master, "job-patch", "make", "sure", env=dict(project.env, SMK_AGENT_JOB="sure"), cwd=root)
		ok(code == 0, "the agent of the job may make", out + err)

		# a run that is stopped while it replaces the patch leaves the former hand-over or the new one, whole
		stopped = ("import os, runpy, sys\nsys.path.insert(0, %r)\nrunpy.run_path(%r, run_name='loaded')\nfrom smk.copies import job_patch\n"
		           "real, target, done = job_patch.PC.replace_atomic, sys.argv[2], []\n"
		           "def stop(src, dst, *a, **k):\n"
		           "\tif os.path.basename(dst) == target and sys.argv[3] == 'before':\n\t\tos._exit(71)\n"
		           "\treal(src, dst, *a, **k)\n"
		           "\tif os.path.basename(dst) == target:\n\t\tos._exit(71)\n"
		           "job_patch.PC.replace_atomic = stop\njob_patch.make_patch('sure', sys.argv[1], target)\n"
		           % (os.path.dirname(master), master))
		show = ("import runpy, sys\nsys.path.insert(0, %r)\nrunpy.run_path(%r, run_name='loaded')\nfrom smk.copies import job_patch\n"
		        "print(job_patch.record('sure', sys.argv[1])['patch'], job_patch.problem('sure', sys.argv[1]))" % (os.path.dirname(master), master))

		def child(code, *args):
			r = subprocess.run([sys.executable, "-I", "-c", code, work, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=project.env, cwd=root, timeout=600)
			return r.returncode, r.stdout.decode("utf-8", "replace").strip()
		for name, when, want in (("second.patch", "before", "sure.patch"), ("second.patch", "after", "second.patch"), ("second.patch", "after", "second.patch")):
			code, out = child(stopped, name, when)
			ok(code == 71, "the run was stopped %s the patch had its place" % when, out)
			ok(child(show) == (0, want + " None"), "stopped %s: the hand-over is %s and in order" % (when, want), str(child(show)))
		tkit.write(script, b"one\nnew\n")
		child(stopped, "second.patch", "before")
		code, out = child(show)
		ok(code == 0 and "does not give tree/" in out, "the former patch is not taken for the changed tree/", out)
		child(stopped, "second.patch", "after")
		ok(child(show) == (0, "second.patch None"), "the new patch in the place of the former one counts", str(child(show)))
		tkit.write(script, b"one\n2\n")
		code, text = run("job-patch", "make", "sure")
		ok(code == 0 and child(show) == (0, "sure.patch None"), "the next make ends it", text)
		for name in os.listdir(work):
			if name.startswith(".job-patch-") or name == "second.patch":
				os.remove(os.path.join(work, name))

		# the record must be whole, and a patch must be the checked one
		with open(records[0], "rb") as stream:
			whole_record = json.load(stream)
		for label, change in (("only files", {"work": None, "source": None}), ("no source", {"source": None}), ("a number", {"patch": 3}),
		                      ("half a next patch", {"next": {"patch": "x.patch"}})):
			data = {k: v for k, v in dict(whole_record, **change).items() if v is not None}
			tkit.write(records[0], json.dumps(data).encode())
			for command in (("job-patch", "check", "sure"), ("job-patch", "make", "sure")):
				code, text = run(*command)
				ok(code == 1 and "cannot be read" in text and "Traceback" not in text, "%s refuses a record: %s" % (command[1], label), text)
		tkit.write(records[0], json.dumps(whole_record).encode())
		with open(patch, "rb") as stream:
			good = stream.read()
		tkit.write(patch, good + b"\n")
		code, text = run("job-patch", "check", "sure")
		ok(code == 1 and "that `job-patch make` checked" in text, "an edited patch is not the checked one", text)
		tkit.write(patch, good)

		# a record that cannot be saved leaves the former patch
		tkit.write(script, b"one\nanother\n")
		if os.name != "nt" and os.geteuid():
			os.chmod(os.path.dirname(records[0]), 0o500)
			try:
				code, text = run("job-patch", "make", "sure")
				ok(code == 1, "make fails when the record cannot be saved", text)
				kept("record not saved")
			finally:
				os.chmod(os.path.dirname(records[0]), 0o700)

		# a long name, the reserved name in another case, the umask
		# Windows without long paths opens nothing behind 259 characters: there the longest name that fits the folder
		long = min(242, 259 - len(os.path.dirname(patch)) - 7) if os.name == "nt" else 242
		code, text = run("job-patch", "make", "sure", "n" * long + ".patch")
		ok(code == 0, "a name of %d bytes" % (long + 6), text)
		code, text = run("job-patch", "make", "sure", "Unmerged.patch")
		ok(code == 1 and "name of the kit" in text, "the reserved name in another case is refused", text)
		if os.name != "nt":
			former = os.umask(0o077)
			try:
				code, text = run("job-patch", "make", "sure", "private.patch")
			finally:
				os.umask(former)
			made = os.path.join(os.path.dirname(patch), "private.patch")
			ok(code == 0 and os.stat(made).st_mode & 0o077 == 0, "make keeps the umask", text)

		# a run that a newer one replaced changes nothing
		rows_file = [os.path.join(f, n) for f, _, names in os.walk(project.state) for n in names if n == "procs.json"][0]
		with open(rows_file, "rb") as stream:
			rows = json.load(stream)
		next(e for e in rows if e.get("agent") == "sure")["run_id"] = "newer"
		tkit.write(rows_file, json.dumps(rows).encode())
		stale = dict(project.env, SMK_AGENT_JOB="sure", SMK_AGENT_RUN="older")
		code, out, err = tkit.run_script(master, "job-patch", "make", "sure", env=stale, cwd=root)
		ok(code == 1 and "newer run" in out + err, "a stale run is refused", out + err)

		# executable bits: of a new file as the header says, of every changed one as in base/
		if os.name != "nt":
			work, base, tree = job("modes")
			added = os.path.join(tree, "run.sh")
			tkit.write(added, b"#!/bin/sh\n")
			os.chmod(added, 0o755)
			code, text = run("job-patch", "make", "modes")
			ok(code == 0, "a new executable file", text)
			patch = os.path.join(work, "modes.patch")
			with open(patch, "rb") as stream:
				made = stream.read()
			tkit.write(patch, made.replace(b"new file mode 100755", b"new file mode 100644"))
			code, text = run("job-patch", "check", "modes")
			ok(code == 1 and "does not give tree/: run.sh" in text, "an edited header of a new file is refused", text)
			tkit.write(patch, made)
			changed = os.path.join(tree, "a.txt")
			tkit.write(changed, b"one\n2\n")
			former = os.stat(changed).st_mode & 0o777
			os.chmod(changed, former | 0o010)
			code, text = run("job-patch", "make", "modes")
			ok(code == 1 and "executable bit changed: a.txt" in text, "an executable bit of the group only is seen", text)
			os.chmod(changed, former | 0o100)
			os.chmod(os.path.join(base, "a.txt"), former | 0o100)
			code, text = run("job-patch", "make", "modes")
			ok(code == 1 and "base/ changed after the copy: a.txt" in text, "a mode changed on both sides is seen", text)

		# a new run of the job that registers during the command changes nothing for it: one look at the registry
		code = ("import sys; sys.path.insert(0, %r); import master as m\nfrom smk.copies import job_patch\nc = m._submod('copies')\n"
		        "rows, looks = c.M.read_procs(), []\nc.M.read_procs = lambda: looks.append(1) or (rows if len(looks) == 1 else "
		        "rows + [dict(rows[0], agent='sure', run_id='new', work_dir=%r)])\n"
		        "job_patch.make_patch = lambda job, work, name: (work, 1)\njob_patch.cli('job-patch', ['make', 'sure'])\n"
		        % (os.path.dirname(master), os.path.join(root, "elsewhere")))
		code, out, err = tkit.run_script("-c", code, env=project.env, cwd=root)
		ok(code == 0 and "elsewhere" not in out, "the checked run and the folder come from one look", out + err)

		# folders made by hand hold no fingerprint
		code, text = run("agent-add", "--from", "master", "hand", "make a patch", "--status", "status-hand.md")
		work = os.path.join(os.path.dirname(work), "hand")
		for name in ("base", "tree"):
			shutil.copytree(source, os.path.join(work, name))
		tkit.write(os.path.join(work, "hand.patch"), b"")
		code, text = run("agent-done", "hand")
		ok(code != 0 and "no fingerprint" in text, "hand-made folders with a patch are refused", text)
		code, text = run("agent-done", "hand", "--force")
		ok(code == 0, "--force closes after an own check", text)
	finally:
		shutil.rmtree(project.tmp, ignore_errors=True)
	return 1 if tkit.failures() else 0


if __name__ == "__main__":
	sys.exit(main())
