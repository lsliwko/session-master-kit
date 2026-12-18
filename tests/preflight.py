"""Local developer checks, installed kit verification and release-note drafts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "session-master-kit"
sys.dont_write_bytecode = True
sys.path.insert(0, str(KIT))
from smk.base import platform_compat as pc  # noqa: E402
from smk.install.installer import kit_payload  # noqa: E402
sys.path.pop(0)

PACKS = ("smoke", "default", "integration")
TREES = ("session-master-kit", "tests", "benchmark", "docs", "examples", ".github")


def check_release_version(root, *, update_readme=False):
	"""Check the latest release against VERSION and optionally refresh the README marker."""
	version = (root / "VERSION").read_text(encoding="utf-8").strip()
	if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
		raise ValueError("VERSION must contain a single MAJOR.MINOR.PATCH version")
	lines = (root / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
	headings = (line.rstrip() for line in lines if line.startswith("## "))
	heading = next(headings, "")
	if heading == "## Unreleased":
		heading = next(headings, "")
	if not re.fullmatch(r"## " + re.escape(version) + r" - \d{4}-\d{2}-\d{2}", heading):
		raise ValueError(f"CHANGELOG.md must start its releases with '## {version} - YYYY-MM-DD'")

	readme = root / "README.md"
	original = readme.read_bytes()
	updated, count = re.subn(rb"^\*\*Version \d+\.\d+\.\d+\*\*", f"**Version {version}**".encode(),
	                         original, flags=re.MULTILINE)
	if count != 1:
		raise ValueError("README.md must have exactly one line starting with **Version X.Y.Z**")
	if updated != original:
		if not update_readme:
			raise ValueError(f"README.md version differs from VERSION ({version})")
		readme.write_bytes(updated)


def digest(path):
	"""Hash a regular file without loading the whole file."""
	h = hashlib.sha256()
	with path.open("rb") as src:
		for block in iter(lambda: src.read(65536), b""):
			h.update(block)
	return h.hexdigest()


def fingerprint(root):
	"""Include root files, runtime, test inputs, path changes and executable bits."""
	files = [p for p in root.iterdir() if p.is_file() and p.name != ".DS_Store"]
	for tree in TREES:
		for folder, dirs, names in os.walk(root / tree, onerror=raise_error):
			dirs[:] = [d for d in dirs if d not in ("__pycache__", ".state")
			           and Path(folder, d) not in (root / "benchmark/results", root / "benchmark/.cache")]
			files.extend(Path(folder, n) for n in names if n != ".DS_Store" and not n.endswith((".pyc", ".pyo")))
	items = [(p.relative_to(root).as_posix(), p.stat().st_mode & 0o111, digest(p)) for p in sorted(files)]
	return hashlib.sha256(json.dumps([sys.version, sys.platform, sys.executable, str(root), items]).encode()).hexdigest()


def raise_error(error):
	"""Refuse a partial file inventory."""
	raise error


def verify(source, installed):
	"""Use the installer's project exclusions and compare every payload path by content."""
	if (installed / KIT.name).is_dir():
		installed = installed / KIT.name
	if not (source / "master.py").is_file() or not (source / "VERSION").is_file() or not installed.is_dir():
		raise ValueError("expected a source kit and an installed kit directory")
	expected, actual = set(kit_payload(source)), set(kit_payload(installed))
	changed = sorted(p for p in expected & actual if digest(source / p) != digest(installed / p))
	for label, paths in (("missing", sorted(expected - actual)), ("changed", changed), ("extra", sorted(actual - expected))):
		for path in paths:
			print(label, path)
	print("Source", (source / "VERSION").read_text(encoding="utf-8").strip(), "-", len(expected), "payload files")
	return int(bool(changed or expected != actual))


def draft(version, paths):
	"""Collect Markdown list entries with their continuation lines in stable file order."""
	entries = {}
	for path in sorted(set(paths)):
		active, item = False, []
		for line in path.read_text(encoding="utf-8").splitlines() + ["##"]:
			heading = re.match(r"^#{1,2}(?:\s|$)", line)
			bullet = re.match(r"^[-*+]\s+(.+)", line)
			if heading or bullet:
				if item:
					entries["\n".join(item).rstrip()] = None
					item = []
				if heading:
					active = line.strip() == "## CHANGELOG " + version
				elif active:
					item = ["- " + bullet[1].rstrip()]
			elif item and line.startswith((" ", "\t")):
				item.append(line.rstrip())
			elif item:
				entries["\n".join(item)] = None
				item = []
	if not entries:
		raise ValueError("no matching CHANGELOG list entries")
	print("##", version, "(draft)")
	print("\n".join(entries))


def execute(argv, log, timeout):
	"""Capture one pack. Exit 77 indicates an unavailable external runner."""
	with log.open("wb") as stream:
		try:
			proc = subprocess.Popen(argv, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream,
			                        stderr=subprocess.STDOUT, **pc.group_kwargs())
		except FileNotFoundError:
			stream.write(b"SKIP runner executable unavailable\n")
			return 77
		try:
			return proc.wait(timeout)
		except subprocess.TimeoutExpired:
			pc.kill_tree(proc, grace=3)
			proc.wait()
			stream.write(b"\nFAIL timed out\n")
			return 124
		except BaseException:
			pc.kill_tree(proc, grace=3)
			proc.wait()
			raise


def result(pack, log, code, external):
	"""Require a complete pack summary before accepting or caching a pass."""
	if external and code == 77:
		return "SKIP"
	if code:
		return "FAIL"
	summary = re.compile(pack + r": (\d+) PASS, (\d+) FAIL, (\d+) SKIP(?: \(\d+(?:\.\d+)?s\))?")
	with log.open(encoding="utf-8", errors="replace") as stream:
		rows = [line.rstrip() for line in stream if line.startswith(pack + ":")]
	match = summary.fullmatch(rows[0]) if len(rows) == 1 else None
	if not match:
		return "FAIL"
	passed, failed, skipped = map(int, match.groups())
	if failed or not (passed or skipped):
		return "FAIL"
	return "SKIP" if skipped else "PASS"


def run(args):
	"""Resume complete local passes only. Always repeat integration and external checks."""
	out = args.out.resolve()
	if ROOT == out or ROOT in out.parents or args.timeout < 1:
		raise ValueError("use a results directory outside the checkout and a positive timeout")
	def prefix(raw):
		"""Require an argument vector, never a shell command."""
		argv = json.loads(raw)
		if not (isinstance(argv, list) and argv and all(isinstance(x, str) and x for x in argv)):
			raise ValueError("runner needs a nonempty JSON array of command arguments")
		return argv

	runner = prefix(args.runner) if args.runner is not None else None
	devices = [prefix(raw) for raw in getattr(args, "device_runner", [])]
	jobs = getattr(args, "jobs", None)
	if jobs is not None and not 1 <= jobs <= 99:
		raise ValueError("--jobs must be between 1 and 99")
	check_release_version(ROOT, update_readme=True)
	out.mkdir(parents=True, exist_ok=True)
	key = fingerprint(ROOT)
	def lane(label, command):
		"""Serialize packs on one target. The legacy runner may share the local device."""
		failed = False
		for pack in dict.fromkeys(args.pack or ["smoke", "default"]):
			external = command is not None
			name = label + pack
			log, receipt = out / (name + ".log"), out / (name + ".json")
			reusable = not external and pack != "integration"
			if args.resume and reusable and receipt.exists() and log.exists():
				try:
					record = json.loads(receipt.read_text(encoding="utf-8"))
				except ValueError:
					record = None
				if record == dict(pack=pack, fingerprint=key, status="PASS", code=0, log=digest(log)):
					print("PASS", name, "(resumed)", log)
					continue
			receipt.unlink(missing_ok=True)
			argv = command + [pack] if external else [sys.executable, "-I", "tests/run-packs.py", "--pack", pack]
			if jobs and not external:
				argv += ["--jobs", str(jobs)]
			code = execute(argv, log, args.timeout)
			status = result(pack, log, code, external)
			if fingerprint(ROOT) != key:
				raise ValueError("inputs changed during " + name + ", rerun preflight")
			record = dict(pack=pack, fingerprint=key, status=status, code=code, log=digest(log))
			receipt.write_text(json.dumps(record) + "\n", encoding="utf-8")
			print(status, name, "exit", code, log, flush=True)
			failed |= status == "FAIL"
		return failed

	with ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
		pending = [pool.submit(lane, "device-%d-" % i, cmd) for i, cmd in enumerate(devices, 1)]
		failed = lane("", None)
		if runner:
			failed |= lane("external-", runner)
		for future in pending:
			failed |= future.result()
	if not runner and not devices:
		print("SKIP external runner (none configured)")
	return int(failed)


def main():
	"""Dispatch only explicitly requested checks."""
	parser = argparse.ArgumentParser(description=__doc__)
	sub = parser.add_subparsers(dest="command", required=True)
	checks = sub.add_parser("run")
	checks.add_argument("--out", type=Path, required=True)
	checks.add_argument("--pack", choices=PACKS, action="append")
	checks.add_argument("--resume", action="store_true")
	checks.add_argument("--runner", help="trusted JSON argv prefix, receives the pack name")
	checks.add_argument("--device-runner", action="append", default=[], help="independent device argv prefix (JSON), repeat once per device")
	checks.add_argument("--jobs", type=int, help="local worker budget")
	checks.add_argument("--timeout", type=int, default=1800)
	check = sub.add_parser("verify")
	check.add_argument("installed", type=Path)
	check.add_argument("--source", type=Path, default=KIT)
	notes = sub.add_parser("draft")
	notes.add_argument("version")
	notes.add_argument("files", nargs="+", type=Path)
	args = parser.parse_args()
	try:
		if args.command == "verify":
			return verify(args.source, args.installed)
		if args.command == "draft":
			return draft(args.version, args.files)
		return run(args)
	except (OSError, ValueError) as exc:
		parser.error(str(exc))


if __name__ == "__main__":
	sys.exit(main())
