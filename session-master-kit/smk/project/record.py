"""The Project record: everything the entry file learns about its project once, handed to the code below it."""
import os

from smk.project import config as config_mod
from smk.project import folders


class Project:
	"""One project as seen by one process: the project folder, the kit folder and its place relative to the project, the merged
	configuration, the state folder, and (on first use) the registry of further folders. Read-only by convention."""
	__slots__ = ("path", "kit_dir", "kit_rel", "config", "state", "_registry", "_registry_built")

	def __init__(self, path, kit_dir, config, state):
		"""Store the values; the registry is built when it is first asked for."""
		self.path = path
		self.kit_dir = kit_dir
		same_drive = os.path.splitdrive(kit_dir)[0] == os.path.splitdrive(path)[0]
		self.kit_rel = os.path.relpath(kit_dir, path).replace(os.sep, "/") if same_drive else kit_dir
		self.config = config
		self.state = state
		self._registry = None
		self._registry_built = False

	@property
	def registry(self):
		"""The registry of the configured projects (smk.project.registry.Registry), or None without a "projects" configuration."""
		if not self._registry_built:
			self._registry = registry_of(self.kit_dir, self.config, self.state, self.path)
			self._registry_built = True
		return self._registry

	@property
	def name(self):
		"""Display name of the project: the configured one, else its folder name."""
		return home_name(self.path, self.config)


def make(kit_dir):
	"""Build the Project record of the kit folder KIT_DIR: the project above an installed kit (else found from the environment and the
	working folder), its merged configuration and its state folder. Nothing is written."""
	kit_dir = os.path.abspath(kit_dir)
	path = folders.project_dir(kit_dir)
	config = folders.usable(path, config_mod.load_config(path, kit_dir))
	return Project(path, kit_dir, config, folders.state_dir(path, config))


def configured_name(config):
	"""Return the optional name of the coordination home."""
	if "project_name" not in config:
		return None
	from smk.project import registry
	return registry.configured_project_name(config)


def home_name(project, config):
	"""Display name of the coordination home."""
	return configured_name(config) or os.path.basename(project)


def registry_of(kit_dir, config=None, state=None, home=None):
	"""Load the optional registry from the coordination home only; None without a "projects" configuration."""
	home = home or folders.project_dir(kit_dir)
	if config is None:
		config = config_mod.load_config(home, kit_dir)
	if not config.get("projects"):
		return None
	from smk.project import names, registry
	entries = config["projects"]
	if isinstance(entries, dict) and all(names.name_only(e) for e in entries.values()):
		return None	# names without folders route nothing
	return registry.Registry(home, state or folders.state_dir(home, config), config, folders.env_rag_dir())
