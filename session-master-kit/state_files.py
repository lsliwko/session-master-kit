"""Old place of the module state_files, now smk/base/state_files.py. Plugins and kit scripts load this file by path
(`_KL.load("smk_state_files", <kit dir>/state_files.py, shared=True)`) or import it from a folder on sys.path; both get the module of the package,
so the whole process shares one instance. No code of its own."""
import os
import sys


def _install():
	"""Make `import smk...` work: the compiled-code loader of this folder (run once per process) puts the package finder on sys.meta_path."""
	kit = sys.modules.get("smk_kit_loader")
	if kit is None or not hasattr(kit, "install"):	# not loaded yet, or loaded by an older kit version in a running program
		name = "smk_kit_loader" if kit is None else "smk_kit_loader_package"
		path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit_loader.py")
		kit = sys.modules.get(name) or type(sys)(name)
		kit.__file__ = path
		with open(path, encoding="utf-8") as f:
			exec(compile(f.read(), path, "exec"), kit.__dict__)
		sys.modules[name] = kit
	kit.install()


_install()
import importlib  # noqa: E402

_real = importlib.import_module("smk.base.platform_compat").state_files()	# platform_compat loads it with the reference it needs
_me = sys.modules.get(__name__)
globals().update({k: v for k, v in vars(_real).items() if k not in ("__name__", "__file__", "__spec__", "__loader__", "__package__", "__doc__", "__builtins__", "__cached__")})
if _me is not None and vars(_me) is globals():	# registered by the loader: everybody who asks for this name gets the module of the package
	sys.modules[__name__] = _real
