"""Share a package import with the master that owns it and with plugins using the old file name."""


def for_master(module, loader):
	"""Bind an imported module once. Keep a replaced loader or another master's private instance."""
	from smk.base import flat
	name = module.__name__.rpartition(".")[2]
	if name == "handover_render":
		name = "handover"
	if loader is not flat.submod:
		return loader(name)
	if name in flat.MODS:
		return flat.MODS[name]
	if getattr(module, "M", None) is not None and module.M is not flat.MASTER:
		return loader(name)
	module.M = flat.MASTER if flat.MASTER is not None else flat.stand_in()
	if name in ("question_paths", "question_pictures"):
		module.PC = module.M.PC
	flat.MODS[name] = module
	return module
