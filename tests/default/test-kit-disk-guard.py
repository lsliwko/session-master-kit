"""The disk guard (`disk_stop_gb`): which commands it refuses below the limit of a project, what stays possible, and where the limit comes from.
The free space is faked; the hooks run in this process on real folders and a real Project record."""
import collections
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)
tkit.load("master")	# puts the package smk of this checkout on the path
from smk.hooks import agent_brief, before_tool  # noqa: E402
from smk.project import settings  # noqa: E402
from smk.project.record import Project  # noqa: E402
from smk.session import disk_guard, git_gate, home  # noqa: E402

Usage = collections.namedtuple("Usage", "total used free")
GB = 1024 ** 3

REFUSED = """make
make dependencies
make tasks
bun run
gradle tasks build
make -p
make -qk
rustc --printer a.rs
rustc a.rs -dumpversion
tox -e py
nox -s lint
pytest -v
cp -rp a b
npm --prefix -w ci
python3 -m pip --log l install x
make -j4 all
nice -n 20 make
sh -c 'make all'
true && ./gradlew build
mvn clean install
make clean all
gradle clean build
cmake --build out
ninja -C out
pytest -q
python3 -m pytest
python3 -I -m unittest x
python3 -Im unittest x
python3 -m build
python3 -m pip install x
python3 -m pip download x
python3 -m pip --quiet wheel x
pythonw -m pytest
python3.12 -m pytest
py -m pytest
python3 -I tests/test-kit-x.py
python3 -W ignore x_test.py
python3 -X dev x_test.py
python3 run-parallel.py
python build.py
python3 test_x.py
bash tests/test-kit.sh
bash build_x.sh
bash test.sh
bash -eo pipefail build.sh
zsh build.sh
dash run-tests.sh
./build.sh
tools/run-packs.py
tools/agents/x-agent.sh job brief.md
./gradlew.bat build
mvnw.cmd package
npm.cmd ci
gmake
ninja
ctest
./mvnw verify
gradle test
ant
msbuild
xcodebuild
cc a.c
gcc a.c
g++ a.cc
clang a.c
clang++ a.cc
javac A.java
rustc a.rs
tox
nox
cp -r a b
rsync -a a/ b/
rsync -a host:a/ b/
ditto a b
cp -r a ab:c
docker run clean
bash -m build.sh
git clone u
git -c a=b clone u
git -C d pull
git fetch
git --git-dir x/.git fetch
cargo build
cargo +nightly build
cargo test
cargo run
cargo install x
cargo bench
cargo fetch
cargo doc
cargo check
go build
go -C d test
go run x.go
go install x
go get x
go mod download
go generate
npm ci
npm --prefix web ci
npm install
npm i x
npm add x
npm run b
npm test
npm t
npm build
npm pack
pnpm -C d install
yarn
yarn --frozen-lockfile
yarn add x
bun add x
pip install x
pip download x
pip wheel y
pip3 install x
pip3 download x
pip3 wheel x
docker pull x
docker build .
docker --context x build .
docker buildx build .
docker buildx bake
docker run x
docker compose up
docker compose -f a.yml run x
docker compose build
docker compose pull
docker compose create
docker save x
docker load
docker cp a b
podman build .
podman buildx build .
podman pull x
podman run x
podman compose up
podman save x
podman load
podman cp a b
brew install x
brew upgrade
brew reinstall x
brew fetch x
apt install x
apt upgrade
apt-get install x
apt-get upgrade
dotnet build
dotnet test
dotnet publish
dotnet restore
dotnet run
swift build
swift test
swift run
hf download x
huggingface-cli download x
ollama pull x
ollama run x
ollama create x
codex exec -m m 'go'
codex -m m e go
codex -c k=v exec go
opencode run go
opencode -m m run go
claude -p go
claude --print go
claude --model m -p go
gemini -p go
gemini --prompt go
copilot -p go
copilot --prompt go
aider -m go
aider --message go
aider --message-file f
python3 -I session-master-kit/master.py agent-run j b.md
python3 session-master-kit/master.py --project one agent-run j b.md
python3 session-master-kit/master.py copy j
./master.py copy-refresh j
cp -r a.md b.bin c
cp -R a b
cp -a a b
cp -pr a b
cp --recursive a b
cp --archive a b
rsync -r a/ b/
cp -r a /dev/null
rsync -a src/ C:/x
rsync -a a/ dir/host:x
npm.ps1 ci
cargo.exe build
cmake --build out -j 4
sudo -E make -j8
env CC=gcc make -C "a b"
bash -x build.sh
python3 -m pytest -q
npm -w a ci
npm --workspace a ci
yarn --cwd d install
pnpm --prefix d install
pip --python py install x
pip --log l install x
pip --proxy p install x
pip3 --log l install x
git --work-tree x fetch
git --namespace n fetch
git --no-pager fetch
git -P pull
pip -q install x
npm -g install x
docker -c x build .
docker -H h build .
docker --host h build .
docker --log-level debug build .
docker -l debug build .
podman --context x build .
docker compose --file a.yml up
docker compose -p n up
docker compose --project-name n up
docker compose --profile n up
docker compose --env-file e up
docker compose --project-directory d up
docker buildx --builder b build .
gcc -v a.c
cd "a b" && make | tee log
docker compose -f a.yml up -d""".split("\n")
ALLOWED = """ls -l
./configure --build x86_64
rustc -vV
rustc --print sysroot
rustc --print=sysroot
cc -dumpversion
gcc -dumpversion
g++ -dumpmachine
clang -dumpversion
clang++ -dumpversion
./gradlew tasks
./gradlew -q projects
gradle properties
gradle dependencies
gradle help
gradle clean tasks
tox -l
tox --listenvs
nox -l
nox --list
ninja -t targets
ninja -ttargets
xcodebuild -list
xcodebuild -showsdks
make -q
make -qp
make -pn
gmake -qp
npm run
pnpm run
yarn run
make help
cmake -E echo --build
cat big.log
grep -rn x .
rm -rf build
find . -name '*.o' -delete
du -sh .
df -h
curl -O http://x
curl -sSL -o big.iso http://x
wget http://x/y
scp big.tar nas:/backup/
dd if=a of=b
tar -xzf a.tgz
tar czf a.tgz a
zip -r a.zip a
unzip a.zip
7z x a.7z
make clean
make -C build clean
make -j 4 clean
make V=1 clean
make distclean
./gradlew -p app clean
./gradlew :app:clean
gradle clean distclean
mvn clean
mvn -f a/pom.xml clean
ninja -C out -t clean
cmake --build out --target clean
npm run clean
yarn run clean
cargo clean
make -n
make -v
make -h
make --just-print
gmake -n
ninja -n
mvn -v
mvnw -v
mvnw -h
gradle -m build
gradle -v
./gradlew --stop
rsync -an a/ b/
rsync -n a/ b/
rsync -a --dry-run a/ b/
rsync -a --remove-source-files big/ d/
rsync -a big/ nas:big/
rsync -a big/ rsync://nas/big/
cp /dev/null big.log
cp docs/agent-status/j.md docs/old/j.md
cp a.md b.md dir
rsync -a a.md d/
ditto a.md d/
javac -version
gcc --version
make --help
git status
git log fetch
git
npm ls
npm
npm token list
npm --prefix=web ls t
npm --silent ls x t
yarn why x
podman compose down
pip list
docker system prune -f
docker rmi x
docker compose down
docker compose logs x
docker compose ps
docker buildx prune -f
docker buildx du
claude --version
claude auth login
codex login
echo make > notes.md
python3 -c 'print(1)'
python3 -c 'pass' build.py
python3 -Ic 'pass' build.py
python3 x.py -m pytest
python3 -m pip list
python3 -m foo install
python3 -m json.tool a
python3 -m
python3
bash latest.sh
bash test.sh.bak
python3 rebuild.py
bash tools/clean.sh
test -f a
ssh host make
python3 -I session-master-kit/master.py t-list
python3 session-master-kit/master.py post 'copy'
cmake -B out
cp a.md b.bin c
rm -rf build && echo ok
du -sh * | sort -h
make -C "my dir" clean
sudo make -C build distclean
V=1 make clean; ls
./gradlew --no-daemon clean
./gradlew :app:clean --stacktrace
mvn -q -f "a b/pom.xml" clean
go clean -cache
yarn cache clean
npm cache clean --force
pip cache purge
pip3 uninstall -y torch
brew cleanup
brew uninstall x
docker compose -f "a b.yml" logs -f x
docker image rm x
podman rmi x
ollama rm big
git log --oneline -5 | head
git -C "a b" diff --stat
git --no-pager log --oneline
git --no-pager grep -n fetch
git --no-pager log --grep pull
git -P show --stat
git --git-dir="x y/.git" log
git branch -a
pip -q show wheel
npm -g uninstall test
cargo +x foo build
apt list --installed
dotnet --info
swift package clean
cmake --version
cmake -E rm -rf build
cmake --install build
gradle --stop
gcc -v
clang -v
cc -v
g++ -v
clang++ -v
javac -v
rustc -v
rustc -V
pytest --version
pytest -h
pytest --collect-only -q
pytest --co
npm install -h
npm help install
yarn -v
cargo build -h
docker build --help
./build.sh --help
./gradlew.bat -v
python3 tests/test_x.py --help
bash -n build.sh
sh -n build.sh
zsh -n build.sh
dash -n build.sh
bash -en build.sh
ninja -h
ctest -N
rsync -avn a/ b/
cp .env.example .env
cp notes.txt notes.bak
cp a.md a.md.bak
cp -p a b
cp --preserve a b
rsync -v a b
cp -r a.md d
sudo du -sh /var/log
env FOO=1 ls
tee status.md
sed -n 1,5p f
python3 -I session-master-kit/master.py post "please copy and build"
python3 -I session-master-kit/master.py t-add "git pull fails"
python3 -m json.tool a.json
python3 -c "print('make')"
codex logout""".split("\n") + ["cat <<'E' > notes.md\nmake all\nE", 'echo "npm install" | tee status.md', 'grep -rn "docker build" . ; sed -n 1,5p f']


class Guard(unittest.TestCase):
	"""A home with the added projects `one` (limit 5) and `two` (none), with 3 GB free."""

	def setUp(self):
		"""Make the folders; fake the free space."""
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.root = root = Path(tmp.name).resolve()
		for name in ("local", "one", "two", "state", "other"):
			(root / name).mkdir()
		self.stack = contextlib.ExitStack()
		self.addCleanup(self.stack.close)
		self.stack.enter_context(mock.patch.dict(os.environ))
		for name in (*git_gate.AGENT_ENV, "SESSION_MASTER_RAG_DIR"):
			os.environ.pop(name, None)
		settings._WARNED.clear()
		self.free, self.read = 3 * GB, []
		self.patch(shutil, "disk_usage", self.usage)
		self.use()

	def usage(self, path):
		"""The faked reading of the disk of PATH."""
		self.read.append(os.path.basename(path))
		if self.free is None:
			raise OSError("no reading")
		return Usage(100 * GB, 0, self.free)

	def patch(self, owner, name, value):
		"""Replace NAME of OWNER until the end of the test."""
		self.stack.enter_context(mock.patch.object(owner, name, value))

	def use(self, one=5, two=None, projects=True, **config):
		"""Take a home with the settings CONFIG and the limits ONE and TWO of its added projects."""
		if config_projects := config.pop("config_projects", None):
			config["projects"] = config_projects
		elif projects:
			config["projects"] = {key: dict({"folder": "../" + key}, **({} if limit is None else {"disk_stop_gb": limit}))
			                      for key, limit in (("one", one), ("two", two))}
		place = self.root / "local"
		record = Project(str(place), str(place / "session-master-kit"), config, str(self.root / "state"))
		for name, value in (("PROJECT_RECORD", record), ("PROJECT", record.path), ("REPO", record.path), ("CONFIG", record.config), ("STATE", record.state),
		                    ("PROJECTS", record.registry)):
			self.patch(home, name, value)

	def shell(self, command, cwd="one", default="home"):
		"""The reason why the guard refuses COMMAND in CWD, or None."""
		return disk_guard.shell(home.PROJECT_RECORD, command, str(self.root / cwd), lambda: default)

	def test_commands_that_write_much_are_refused(self):
		"""Builds, tests, copies, downloads and agent starts."""
		for command in REFUSED:
			with self.subTest(command=command):
				self.assertIsNotNone(self.shell(command))

	def test_other_commands_stay_possible(self):
		"""Reading, deleting, clean targets, status files and master.py."""
		for command in ALLOWED:
			with self.subTest(command=command):
				self.assertIsNone(self.shell(command))
		self.assertEqual(self.read, [], "the disk is read for a refusable command only")

	def test_the_sentence(self):
		"""It names the free space, the limit, the project and the command."""
		self.assertEqual(self.shell("make"), "BLOCKED (disk space): only 3.00 GB free on the disk of project one, below its limit of 5 GB, so a command "
		                 "that writes much (make) is refused; reading, deleting, status files, the handover and the other master.py commands still work.")
		self.assertEqual(self.read, ["one"], "one reading, of the project's folder")

	def test_limit(self):
		"""Refused only below the limit; a failed reading never blocks."""
		for free, refused in ((5 * GB - 1, True), (5 * GB, False), (None, False)):
			self.free = free
			self.assertIs(self.shell("make") is not None, refused, free)

	def test_limit_of_each_project(self):
		"""No value: nothing is read or refused; an added project does not take the home's value; 0 is off."""
		self.use(one=None, disk_stop_gb=5)
		self.assertIsNone(self.shell("make"))
		self.assertEqual(self.read, [])
		self.assertIn("project home,", self.shell("make", "local"))
		self.assertEqual(self.read, ["local"])
		self.use(one=0, two=2.5)
		self.read.clear()
		with contextlib.redirect_stderr(io.StringIO()) as err:
			self.assertIsNone(self.shell("make"))
		self.assertEqual((self.read, err.getvalue()), ([], ""), "0 is off, without a warning")
		self.assertIsNone(self.shell("make", "two"))
		self.free = 2 * GB
		self.assertIn("limit of 2.5 GB", self.shell("make", "two"))

	def test_the_project_of_a_command(self):
		"""The folder that a command runs in counts, also after `cd`; outside every project the given one."""
		self.assertIsNotNone(self.shell("cd ../one && make", "two"))
		self.assertIsNone(self.shell("cd ../two && make", "one"))
		self.assertIsNotNone(self.shell("make", "other", default="one"))
		self.assertIsNone(self.shell("make", "other", default="two"))
		self.assertIsNotNone(self.shell("cd $X && make", "two", default="one"))
		self.assertIsNone(self.shell("ssh host make", default="one"), "it writes on another machine")

	def test_the_folder_that_an_option_names(self):
		"""`-C DIR` and such count when DIR lies in a registered project; the last one decides; else the folder of the shell."""
		for command in ("make -C ../one", "npm --prefix ../one ci", "git -C ../one pull", "git --git-dir=../one/.git fetch", "git --work-tree ../one pull",
		                "make --directory=../one", "yarn --cwd ../one install", "gradle --project-dir ../one build", "make -C ../two -C ../one"):
			with self.subTest(command=command):
				self.assertIn("project one,", self.shell(command, "local") or "")
		self.assertIsNone(self.shell("make -C ../two", "one"))
		self.assertIsNone(self.shell("make -C ../one -C ../two", "local"))
		self.assertIn("project one,", self.shell("make -C sub", "one"))
		self.assertIn("project one,", self.shell("make -C ../other", "one"))
		self.assertIn("project one,", self.shell("make -C", "one"))

	def test_folders_as_the_shell_knows_them(self):
		"""A variable that is set, brackets in a name, and a folder that only the disk knows to be that of a project."""
		os.environ["SMK_TEST_DIR"] = str(self.root / "one")
		self.assertIn("project one,", self.shell("cd $SMK_TEST_DIR && make", "two"))
		with mock.patch.object(home.PROJECT_RECORD.registry, "on_disk", return_value="one"):
			self.assertIn("project one,", self.shell("make", "other"))
		(self.root / "o[d]").mkdir()
		self.use(projects=False)
		self.use(one=None, projects=False, config_projects={"odd": {"folder": "../o[d]", "disk_stop_gb": 5}})
		self.assertIn("project odd,", self.shell("cd 'o[d]' && make", "."))

	def test_without_a_limit_nothing_is_done(self):
		"""The command is not read and the project of the agent not asked for."""
		self.use(one=None)
		with mock.patch.object(disk_guard.shell_commands, "read", side_effect=AssertionError("read")):
			self.assertIsNone(disk_guard.shell(home.PROJECT_RECORD, "make", str(self.root), lambda: self.fail("asked")))
		self.use(projects=False)
		with mock.patch.object(disk_guard.shell_commands, "read", side_effect=AssertionError("read")):
			self.assertIsNone(self.shell("make", "local"))

	def test_without_added_projects(self):
		"""A home alone has its limit at the top level."""
		self.use(projects=False, disk_stop_gb=4)
		self.assertIn("project home,", self.shell("make", "local"))
		self.assertEqual(self.read, ["local"])

	def test_wrong_value(self):
		"""One line names a wrong value; no limit applies."""
		for wrong in ("5", True, -1, [5], float("nan")):
			settings._WARNED.clear()
			self.use(one=wrong, disk_stop_gb=wrong)
			for folder, where in (("one", "projects.one."), ("local", "")):
				with contextlib.redirect_stderr(io.StringIO()) as err:
					self.assertIsNone(self.shell("make", folder), wrong)
				self.assertIn("session-master: %sdisk_stop_gb: expected a number of GB; no limit applies" % where, err.getvalue())

	def hook(self, run, tool, inputs, cwd="one"):
		"""What the hook function RUN prints for a call of TOOL."""
		data = dict(tool_name=tool, tool_input=inputs, cwd=str(self.root / cwd) if cwd else "", session_id="s", hook_event_name="PreToolUse")
		out = io.StringIO()
		with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
			run()
		return out.getvalue()

	def test_tool_hook(self):
		"""The PreToolUse hook refuses the command, not reading it or file tools."""
		self.patch(before_tool.loader, "plugin_hook_checks", lambda data: ([], []))
		self.patch(before_tool.common, "record_file_write", lambda data: None)
		self.patch(before_tool.common, "_record_refusal", lambda *a: None)
		self.assertIn("BLOCKED (disk space)", self.hook(before_tool.hook, "Bash", {"command": "make"}))
		self.assertNotIn("disk space", self.hook(before_tool.hook, "Bash", {"command": "ls"}))
		self.assertNotIn("disk space", self.hook(before_tool.hook, "apply_patch", {"command": "make"}))
		self.assertNotIn("disk space", self.hook(before_tool.hook, "Write", {"file_path": str(self.root / "one" / "docs" / "a.md"), "content": "make"}))

	def test_tool_hook_uses_the_project_of_the_agent(self):
		"""Outside every project the command counts for the project of the agent."""
		os.environ["SESSION_MASTER_PROJECT_ID"] = "one"
		self.use()
		data = dict(tool_name="Bash", tool_input={"command": "make"}, cwd=str(self.root / "other"), project_id="home")
		self.assertIn("project one,", before_tool._disk_space(data))

	def test_tool_hook_uses_the_project_of_the_call(self):
		"""Without an agent the project that the hook found counts; a home alone needs no registry."""
		data = dict(tool_name="Bash", tool_input={"command": "make"}, cwd=str(self.root / "other"), project_id="one")
		self.assertIn("project one,", before_tool._disk_space(data))
		self.use(projects=False, disk_stop_gb=5)
		data.pop("project_id")
		self.assertIn("project home,", before_tool._disk_space(data))

	def test_tool_hook_uses_the_folder_of_the_call(self):
		"""`workdir` of the tool input, as some hosts send it."""
		data = dict(tool_name="Bash", tool_input={"command": "make", "workdir": str(self.root / "one")}, cwd=str(self.root / "other"))
		self.assertIn("project one,", before_tool._disk_space(data))

	def test_native_agent_start(self):
		"""The brief hook refuses the Agent tool below the limit, also for exempt types."""
		inputs = {"prompt": "x", "subagent_type": next(iter(agent_brief.EXEMPT), "Explore")}
		self.patch(agent_brief, "_REC", home.PROJECT_RECORD)
		self.assertIn("so an agent start is refused", self.hook(agent_brief.main, "Agent", inputs))
		self.assertNotIn("disk space", self.hook(agent_brief.main, "Agent", inputs, cwd="two"))
		self.assertNotIn("disk space", self.hook(agent_brief.main, "Agent", inputs, cwd="other"), "outside every project the home's limit counts")
		with mock.patch.object(os, "getcwd", return_value=str(self.root / "one")):	# a payload without a folder
			self.assertIn("project one,", self.hook(agent_brief.main, "Agent", inputs, cwd=None))


if __name__ == "__main__":
	unittest.main()
