"""The project of this process: folders, configuration, registry of further projects and the Project record.

An entry file calls build(KIT_DIR) once; the record is also stored as `smk.project.current`. A process serves one project: a later call
(tests that load the kit again under another environment) replaces `current`, and code that must keep its own record holds the
object that build() returned."""
from smk.project import config, folders
from smk.project.record import Project, home_name, make, registry_of

current = None


def build(kit_dir):
	"""Build the Project record of the kit folder KIT_DIR, make it `smk.project.current` and return it."""
	global current
	current = make(kit_dir)
	return current
