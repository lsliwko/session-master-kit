"""Loader of the modules that still live in the kit folder as files (ledger.py, copies.py, ...): each one is loaded once per master and gets the master
module as `M`. The entry file sets KL (the kit_loader of the process), KIT (the kit folder) and MASTER (the module that stands for master.py)."""
import importlib
import importlib.util
import os
import sys

KL = None
KIT = None
MASTER = None
stand_in = None
MODS = {}


def submod(name):
	"""Load (once) and return the module NAME (reporting, ledger, installer, ...) of the kit folder, bound to the master as M."""
	mod = MODS.get(name)
	if mod is None:
		prev = sys.dont_write_bytecode
		sys.dont_write_bytecode = True
		try:
			spec = KL.spec("session_master_" + name, os.path.join(KIT, name + ".py"))
			mod = importlib.util.module_from_spec(spec)
			mod.M = MASTER if MASTER is not None else stand_in()
			spec.loader.exec_module(mod)
		finally:
			sys.dont_write_bytecode = prev
		MODS[name] = mod
	return mod
