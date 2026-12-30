"""Compatibility entry for the provider registry, also loaded by file path under Python -I."""


def _kit_loader():
	"""Return kit_loader.py (module loader with the compiled-code cache) of this folder, run once per process."""
	import os
	import sys
	mod = sys.modules.get("smk_kit_loader")
	if mod is None:
		path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kit_loader.py")
		mod = type(sys)("smk_kit_loader")
		mod.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), mod.__dict__)
		sys.modules["smk_kit_loader"] = mod
	return mod


_KL = _kit_loader()
if hasattr(_KL, "install"):
	_KL.install()	# `import smk.project` needs the package finder, also when platform_compat was loaded before


def _package():
	"""A second installation shares smk.base but has its own package and relative imports."""
	import os
	kit = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	_KL.load("smk_platform_compat", os.path.join(kit, "platform_compat.py"), shared=True)
	import smk
	if os.path.dirname(os.path.dirname(os.path.abspath(smk.__file__))) == kit:
		import smk.providers as providers  # refresh a stale parent attribute after an embedding host restored sys.modules
		if getattr(providers, "_HERE", None) == kit:
			return providers
	path = os.path.join(kit, "smk", "providers", "__init__.py")
	return _KL.load("_smk_hosts_" + os.fsencode(kit).hex(), path, shared=True)


_package().compat.export(globals())
del _package
