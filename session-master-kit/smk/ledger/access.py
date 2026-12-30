"""The ledger of one master. Import its commands only when that master needs a ledger."""
import sys


def current(loader):
	"""Use the package directly for the first host. Preserve private hosts and replacements."""
	from smk.base import flat
	if loader is not flat.submod:
		return loader("ledger")
	if "ledger" in flat.MODS:
		return flat.MODS["ledger"]
	from smk.ledger import host
	if not hasattr(host, "module_loader") or host._resolver is not None:
		return loader("ledger")	# another master owns this package
	if "smk.ledger.store" in sys.modules:
		# Standalone readers such as the dashboard keep their unbound store. Only the private
		# ledger gets a host and its database path, just as when ledger.py was loaded first.
		return loader("ledger")
	from smk.ledger import legacy
	if legacy.M is None:	# a process started before the update
		return loader("ledger")
	flat.MODS["ledger"] = legacy
	return legacy


def for_host(module, host):
	"""Use the loader registered by this ledger, also for a host retained across an update."""
	from smk.base.binding import for_master
	loader = host.module_loader() if hasattr(host, "module_loader") else host.submod
	return for_master(module, loader)
